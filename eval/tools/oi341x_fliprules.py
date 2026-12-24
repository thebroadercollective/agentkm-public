"""PREREG-oi341x Rev 1 §D (session 113, lane L-PKD) — the PER-LEVER FLIP RULES, read offline from frozen captures.

SESSION-PLAN §2 / fold r1-7 (one rule per lever, each on its own evidence — R-112-5), the lane PLAN rev 1.1 row 3 with
the Fable plan-review r1 folds 1-3, 6, 9, the branch-review r1 folds (MAJOR 1: R-SEL's PRIMARY contrast is document_first
vs the SAME passage count in rerank order — R-113-5 "flips only if it BEATS the same number of passages"; MINOR 2: the en/ru
stratum is selected by its STRATUM tag, never by pair membership) and the owner rulings R-113-5 (D-1 = (a)) and R-113-6
(a separate rule R-COUNT for the passage-count lever).
REPORT-ONLY (LANE-RULES 11): each rule's output is a RECOMMENDATION to the controller ("flip-recommended" /
"no-flip" / "UNREADABLE") with every term by key — never a verdict word, never a ``km.strata_gates`` row.

MECHANISM, NOT PROSE: reading the EN/RU stratum REQUIRES the PREREG to verify as pinned (``km.evalx.runner.
verify_prereg_pin``: pinned_tag line, tag resolves, file tracked, unchanged since the tag); there is no unverified
override for it. The PILOT-only reading (the rules' (c) and (d), and R-LLMK's N selection) needs no pin — its labels
were read in session 112 and it selects nothing the en/ru labels could change.

The rule PARAMETERS are read from the PREREG itself (a ``flip-rule-params`` block), so the pinned document is the one
source; a missing key refuses.

Common terms (per rule; both populations all_judged / on_pair; field "exact"; the harness hit rule via rp_readings):
  readable     every contrast the rule reads has ``unreadable == []`` (an un-pooled selection is UNREADABLE — never
               report-only; Fable r1 fold 9) and every arm it names is in the capture
  direction    net = better - worse >= net_min_all_judged (all_judged) AND >= net_min_on_pair (on_pair); printed with
               the EXACT sign-flip null P(net >= threshold | k non-tied questions) beside it (Fable r1 fold 3) — at the
               pilot's sizes that null is 0.19-0.38, so the WORSE-SET clause below is the load-bearing one
  worse-set    every worse question classified from the capture (LEFT_POOL / BELOW_TAU / DISPLACED / DOC_ORDER); the
               rule's LEVER class may carry <= lever_class_worse_max worse questions and fewer than ``better``
  en/ru        the en/ru cell = the rows whose ``stratum`` is ``enru`` (the loader stamps it; a pilot en-en row never enters)
               net >= 0 in both populations; absent -> UNREADABLE
  known-worse  the rule applied to its known-worse contrast(s) must NOT recommend; if one would, the rule is NOT
               DISCRIMINATING and recommends nothing
Rules:
  tau      a contrast whose two arm records differ in tau or rerank identity is REFUSED (UNREADABLE, cross-tau /
           cross-identity; R-113-9 moved the shipped Qwen3 tau 0.10 -> 0.50); every rule also reports ``by_stratum``
  R-POOL   pool_mode union_quotas: U.head12 vs T10.head12; lever class LEFT_POOL; known-worse U.ushuf12, d25.head12
  R-SEL    selection_mode document_first, on the ACTIVE subset only (questions whose >= tau count exceeds the ceiling 38 —
           elsewhere the lever cannot act): n_active >= r_sel_n_active_min else UNREADABLE; PRIMARY UDF vs U.headN
           (N = |docfirst38|, the same passage count in rerank order: document_first must BEAT it — direction, worse-set
           DOC_ORDER, en/ru cell); UDF vs U12 is REPORT-ONLY (it carries the count effect, R-COUNT's business); a null
           lever (UDF == headN everywhere) reads no-flip; known-worse U.randN vs U.headN (active subset)
  R-COUNT  the passage-count lever (keep_top / ceiling): U.headN vs U.head12 AND U.headN vs T10.head12; lever class
           DISPLACED. On UheadN_vs_U12 the worse-set term is VACUOUS (headN is a superset of head12, so recall cannot
           drop): the load-bearing worse-set is the one vs T10. Known-worse U.fusedN (the same count in fused order, no
           reranker) vs U.head12 — it can only separate where the reranker's order matters (where the >= tau set is
           smaller than N the two select largely the same chunks), and it is unjudged on the pilot
  R-LLMK   the LLM-keyword leg at ONE N: <r_llmk_arm_template>@N.head12 vs the base arm's head12 (the arm names come
           from the PREREG templates only — since R-114-7 LLMKX@N, the translated leg), read on the EN/RU stratum ALONE
           (fold 6); SAME cells direction + worse-set, CROSS cells harm only (lever-class worse <= max); STRUCK unless
           the arm beats every known-worse template (net >= 1 each); lever class LEFT_POOL or NEWCOMER. The BASE is T10
           (the shipped pool; controller decision under R-112-5 — the leg must not depend on the pool_mode lever); a harm
           line (same-cell worse-set, cross-cell harm) is READABLE only where the harm-probe template's arm registers
           worse > 0 in that cell class, else "not demonstrated"; the secondary template is a REPORT-ONLY line

Session 114 (lane L-RD; SESSION-PLAN §5 F2 / F3 / F5 / NIT 9; owner rulings R-114-4 / R-114-5 / R-114-6):
  classes  the PREREG ``priority_classes`` (pair -> P1 | P2 | P3, checked against ``derive_priority_class``) — REQUIRED by
           the reading; a capture pair without a class refuses. Every rule prints ``by_class`` (P1 first). The en/ru cell
           term is the CLASS CHAIN per population: P1 >= 0 and P1+P2 >= 0 (a higher-class loss is never offset by a
           lower-class gain); the link P1+P2+P3 (= the pooled net) is printed report-only; no P1 question in
           the en/ru cell -> UNREADABLE. R-SEL is REPORT-ONLY (R-114-1).
  R-LLMK   a LIVE lever (R-114-4): N = ``r_llmk_fixed_n`` (the pilot argmax is report-only); dispositions
           REVERT-recommended / KEEP-with-evidence / KEEP-NO-EVIDENCE (``_llmk_reading``); CROSS harm per priority class
           with separate caps; harm probes per (cell, class).
  family   (branch review r1 MAJOR 1, route (ii)) ``--alignment-map`` (L-TX's PER-PASSAGE alignment, JSONL
           {doc_sha256, char_start, char_end, group}) -> the ``family_collapsed`` population: a unit groups with its
           ALIGNED copies in other documents — REQUIRED for R-LLMK unless the PREREG says ``r_llmk_family_collapsed:
           "report-only"`` (a required reading without the map refuses); report-only for R-POOL / R-COUNT.
           ``--family-map`` (doc sha256 -> family id) -> ``family_document_bound``: REPORT-ONLY everywhere; there two
           units of one document never merge (``_bound_groups``, D-7). Round 3: the alignment map is TRUSTED — two
           units of one document share a family_collapsed group only when the map bridges both to another document.
  controls (R-114-7 / D-10) a known-worse or harm-probe arm ABSENT on a question, or whose pool EQUALS the base's there
           (a fall-open), is excluded from that control's contrast on that question and named.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rp_readings import (  # noqa: E402
    CEILING,
    KEEP_TOP,
    POPULATIONS,
    _overlaps,
    compare,
    judged_pairs,
    recall_band,
    relevant_units,
    select,
)

__all__ = [
    "DISPOSITIONS",
    "ENRU_PAIRS",
    "FAMILY_COLLAPSED",
    "FAMILY_DOCUMENT_BOUND",
    "FlipRefused",
    "GroupFn",
    "PRIORITY_CLASSES",
    "classify_worse",
    "derive_priority_class",
    "extra_selections",
    "alignment_group_fn",
    "alignment_key",
    "alignment_groups",
    "family_document_bound_fn",
    "family_document_bound_groups",
    "identity_groups",
    "load_alignment_map",
    "load_family_map",
    "load_manifest_shas",
    "parse_params",
    "read_rules",
    "read_selections",
    "select_llmk_n",
    "sign_flip_null",
]

ENRU_PAIRS = ("en-en", "en-ru", "ru-en", "ru-ru")
SAME_PAIRS = ("en-en", "ru-ru", "zh-zh", "es-es")
CROSS_PAIRS = ("en-ru", "ru-en", "en-zh", "zh-en", "en-es", "es-en", "en-de")
PARAMS_OPEN = "<!-- flip-rule-params -->"
PARAMS_CLOSE = "<!-- /flip-rule-params -->"
#: the session-114 amendment keys: optional at parse (read_selections / oi341x_enru price), REQUIRED by main's reading
AMENDMENT_PARAMS = ("priority_classes", "r_llmk_fixed_n", "r_llmk_family_collapsed")
REQUIRED_PARAMS = (
    "net_min_all_judged",
    "net_min_on_pair",
    "lever_class_worse_max",
    "r_sel_n_active_min",
    "r_llmk_base_arm",
    "r_llmk_arm_template",
    "r_llmk_known_worse_templates",
    "r_llmk_grid",
    "r_llmk_harm_probe_template",
)


#: Rev 3 DRAFT (session 116, lane L-PR3) OPTIONAL keys — each validated when present and ABSENT from Rev 2, so a Rev 2
#: reading is byte-identical: ``r_count_strata`` (OI-534), ``r_pool_production_arm_template`` /
#: ``r_pool_production_base_template`` (a report-only production-shaped R-POOL row), ``r_llmk_harm_sensitivity`` (OI-536)
STRATA = ("pilot", "enru", "w9f-enru", "w9f-oi341")
#: session 133 (lane RCB, PLAN-W9F43 S1 (a); PREREG-oi341x R3.0 "the reader loads the fresh store's strata"): the W9-F
#: strata — ``w9f-enru`` (the 30 en/ru questions re-captured on the current store) and ``w9f-oi341`` (the 94 non-visual
#: OI-341 questions). Both hold en/ru pairs ONLY (the loader refuses any other pair), so each is an en/ru stratum
W9F_STRATA = ("w9f-enru", "w9f-oi341")
#: the strata whose questions form the EN/RU CELL (``_is_enru``): the session-114 round and the two W9-F strata
EN_RU_STRATA = ("enru", *W9F_STRATA)
#: every selection name the reader computes (rp_readings.select + extra_selections)
SELECTIONS = ("head12", "head38", "docfirst38", "ushuf12", "fused12", "headN", "randN", "fusedN")
PRODUCTION_KEYS = ("r_pool_production_arm_template", "r_pool_production_base_template")
#: the harm-sensitivity contrasts that COUNT toward a demonstrable harm line, and those only PRINTED beside them (R-116-12:
#: KNear@N counts, U.ushuf12 is report-only)
SENSITIVITY_KEYS = ("r_llmk_harm_sensitivity", "r_llmk_harm_sensitivity_report_only")
#: Rev 3 R3.9 (session 132, lane RRR) OPTIONAL keys, absent = the session-116 draft: A1 the MIN of two blind grades,
#: A2 unanchored questions excluded and counted, A3 R-COUNT's floors scaled over the MOVABLE governed questions
#: round 4 (owner ruling R-132-12): r_count_kw_must_fail — R-COUNT's built-in known-worse must FAIL the rule, else NO READING;
#: r_count_seeded_known_good — a SEEDED known-good copy (eval/tools/oi341x_seed.py) read through R-COUNT's own parts must read
#: "use more" (every primary contrast direction + worse-set), else NO READING
R39_BOOL_KEYS = (
    "r_second_grade_min",
    "r_unanchored_exclude",
    "r_count_kw_must_fail",
    "r_count_seeded_known_good",
)
R39_FLOOR_KEY = "r_count_floor_frac"
#: R3.9 (round 3): the REGISTERED minimum of movable governed questions below which R-COUNT reads UNREADABLE (NO READING)
R39_MOVABLE_MIN_KEY = "r_count_n_movable_min"
#: session 133 (lane SEEDFIX; Fable rcount-reading r1 MAJOR-1, owner ruling R-133-17: the fix is owed BEFORE THE NEXT TAG) —
#: how the R-132-12 (2) seeded known-good treats an UNJUDGED REFILL: a chunk the seeding pulls into one of R-COUNT's
#: selections (``SEEDED_SELECTIONS``) that the same real selection did not hold and no labelling round pooled. ABSENT = the
#: Rev 3 behaviour (the refill is an un-pooled selected chunk, so the seeded copy reads UNREADABLE — a pool-DEPTH property,
#: not a lever or reader property). "miss" = the refill is read as a judged NON-relevant chunk (the review's option) — the
#: ONLY value ("unseed" was built and REMOVED, Fable seedfix r1 MAJOR-3: on a pool built to the real depth it reverts the
#: refill-exposed questions to their real rows and its failure surfaces only after the tag). The REAL reading's path is
#: untouched: the key is read by ``_check_rev3`` (validation), ``_seeded_check`` and pincheck's refill-coverage class only.
SEEDED_UNJUDGED_KEY = "r_count_seeded_unjudged"
SEEDED_UNJUDGED_POLICIES = ("miss",)
#: the (arm, selection) pairs R-COUNT reads (its primary contrasts + its built-in known-worse) — the refill audit's scope
SEEDED_SELECTIONS = (("U", "headN"), ("U", "head12"), ("T10", "head12"), ("U", "fusedN"))
#: R-114-5/6 language-pair PRIORITY classes, highest first (the order every by-class view prints in)
PRIORITY_CLASSES = ("P1", "P2", "P3")
#: R-114-6's P1 evidence languages: the RETRIEVAL first-class set (R-110-4; oi341x_draw.PINNED_KEYWORD_LANGUAGES) minus en
P1_EVIDENCE_LANGUAGES = ("ru", "zh", "es")
_PAIR_RE = re.compile(r"^[a-z]{2,3}-[a-z]{2,5}$")
#: the translation-family population (R-114-4 / lane rule 25): REQUIRED for R-LLMK, report-only elsewhere
FAMILY_COLLAPSED = "family_collapsed"
FAMILY_COLLAPSED_MODES = ("required", "report-only")
#: the DOCUMENT-level family grouping (``--family-map``): REPORT-ONLY everywhere, named by its predicate — a family's units
#: merge only when no two of them share a document (branch review r1 MAJOR 1: a document-level map cannot tell distinct
#: passages apart, so it must never gate)
FAMILY_DOCUMENT_BOUND = "family_document_bound"
#: populations computed over GROUPS of the all_judged units (each needs its GroupFn in ``groupings``)
GROUPED_POPULATIONS = (FAMILY_COLLAPSED, FAMILY_DOCUMENT_BOUND)
#: R-LLMK's LIVE-LEVER dispositions (R-114-4: the leg is ON; SESSION-PLAN §5 F5)
DISPOSITIONS = ("REVERT-recommended", "KEEP-with-evidence", "KEEP-NO-EVIDENCE")
#: a population's GROUPING seam: one question's relevant units -> groups; a group is hit when ANY member unit is hit.
#: identity_groups = every unit its own group (== all_judged); family_groups = one group per translation family.
GroupFn = Callable[[list[Mapping[str, Any]]], list[list[Mapping[str, Any]]]]


class FlipRefused(RuntimeError):
    """A pre-condition does not hold (unpinned PREREG for the en/ru stratum, a missing parameter); nothing read."""


# ---------------------------------------------------------------------------
# parameters, null, selections
# ---------------------------------------------------------------------------


def parse_params(prereg_text: str, *, alignment_map_given: bool | None = None) -> dict[str, Any]:
    """The ``key: value`` lines between the params markers (JSON values where they parse, else strings).

    ``alignment_map_given`` (main passes it; None = not a reading, e.g. read_selections / oi341x_enru price): a reading
    with ``r_llmk_family_collapsed: "required"`` REFUSES unless it was run with ``--alignment-map`` (branch review r1
    MAJOR 1 route (ii) (d): the required population must be the PER-PASSAGE alignment grouping, never a document-level
    one)."""
    if PARAMS_OPEN not in prereg_text or PARAMS_CLOSE not in prereg_text:
        raise FlipRefused("the PREREG carries no flip-rule-params block")
    block = prereg_text.split(PARAMS_OPEN, 1)[1].split(PARAMS_CLOSE, 1)[0]
    out: dict[str, Any] = {}
    for line in block.splitlines():
        m = re.match(r"^\s*([a-z0-9_]+)\s*:\s*(.+?)\s*$", line)
        if not m:
            continue
        raw = m.group(2)
        try:
            out[m.group(1)] = json.loads(raw)
        except json.JSONDecodeError:
            out[m.group(1)] = raw
    missing = [k for k in REQUIRED_PARAMS if k not in out]
    if missing:
        raise FlipRefused(f"flip-rule-params lacks {missing}")
    if not isinstance(out["r_llmk_grid"], list) or not all(
        isinstance(n, int) for n in out["r_llmk_grid"]
    ):
        raise FlipRefused(
            "r_llmk_grid must be a JSON list of ints — filled from L-KW's pre-registered grid BEFORE the tag"
        )
    if not isinstance(out["r_llmk_known_worse_templates"], list):
        raise FlipRefused("r_llmk_known_worse_templates must be a JSON list")
    # session 114 (lane L-RD) keys: validated when present; REQUIRED at read time (main / read_rules), NOT here — so
    # oi341x_enru's price, which reads read_selections on the un-amended PREREG, keeps working
    if "priority_classes" in out:
        _check_priority_classes(out["priority_classes"])
    if "r_llmk_fixed_n" in out:
        n = out["r_llmk_fixed_n"]
        if isinstance(n, bool) or not isinstance(n, int) or n not in out["r_llmk_grid"]:
            raise FlipRefused(
                f"r_llmk_fixed_n {n!r} must be an int member of r_llmk_grid {out['r_llmk_grid']} (an N outside the "
                "grid was never pooled: its selection would read UNREADABLE)"
            )
    fc = out.get("r_llmk_family_collapsed", "required")
    if fc not in FAMILY_COLLAPSED_MODES:
        raise FlipRefused(f"r_llmk_family_collapsed {fc!r} must be one of {FAMILY_COLLAPSED_MODES}")
    if fc == "required" and alignment_map_given is False:
        raise FlipRefused(
            'r_llmk_family_collapsed is "required" but the reading was run without --alignment-map (the per-passage '
            'alignment map of lane L-TX): pass it, or pre-register "report-only"'
        )
    if "net_min_family_collapsed" in out and (
        isinstance(out["net_min_family_collapsed"], bool)
        or not isinstance(out["net_min_family_collapsed"], int)
    ):
        raise FlipRefused("net_min_family_collapsed must be an int")
    _check_rev3(out)
    return out


def _check_rev3(out: Mapping[str, Any]) -> None:
    """The Rev 3 DRAFT keys (session 116, lane L-PR3), validated only when present (absent = Rev 2 behaviour)."""
    if "r_count_strata" in out:
        v = out["r_count_strata"]
        if not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v):
            raise FlipRefused(
                f"r_count_strata {v!r} must be a non-empty JSON list of stratum tags {STRATA}"
            )
        bad = [x for x in v if x not in STRATA]
        if bad:
            raise FlipRefused(f"r_count_strata names an unknown stratum {bad} (known: {STRATA})")
    if (PRODUCTION_KEYS[0] in out) != (PRODUCTION_KEYS[1] in out):
        raise FlipRefused(f"{PRODUCTION_KEYS} come as a pair (the production arm and its base)")
    for key in SENSITIVITY_KEYS:
        if key not in out:
            continue
        v = out[key]
        if (
            not isinstance(v, list)
            or not v
            or not all(
                isinstance(x, list) and len(x) == 2 and all(isinstance(y, str) for y in x)
                for x in v
            )
        ):
            raise FlipRefused(
                f"{key} {v!r} must be a non-empty JSON list of [arm template, selection] pairs"
            )
        bad = [x[1] for x in v if x[1] not in SELECTIONS]
        if bad:
            raise FlipRefused(f"{key} names an unknown selection {bad} (known: {SELECTIONS})")
    for key in R39_BOOL_KEYS:
        if key in out and not isinstance(out[key], bool):
            raise FlipRefused(f"{key} {out[key]!r} must be a JSON boolean")
    if R39_FLOOR_KEY in out:
        v = out[R39_FLOOR_KEY]
        if isinstance(v, bool) or not isinstance(v, int | float) or not 0 < float(v) <= 1:
            raise FlipRefused(f"{R39_FLOOR_KEY} {v!r} must be a number in (0, 1]")
    if R39_MOVABLE_MIN_KEY in out:
        v = out[R39_MOVABLE_MIN_KEY]
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise FlipRefused(f"{R39_MOVABLE_MIN_KEY} {v!r} must be an integer >= 1")
        if R39_FLOOR_KEY not in out:
            raise FlipRefused(
                f"{R39_MOVABLE_MIN_KEY} needs {R39_FLOOR_KEY} (the movable count is A3's)"
            )
    if SEEDED_UNJUDGED_KEY in out:
        v = out[SEEDED_UNJUDGED_KEY]
        if v not in SEEDED_UNJUDGED_POLICIES:
            raise FlipRefused(
                f"{SEEDED_UNJUDGED_KEY} {v!r} must be one of {SEEDED_UNJUDGED_POLICIES}"
            )
        if out.get("r_count_seeded_known_good") is not True:
            raise FlipRefused(
                f"{SEEDED_UNJUDGED_KEY} needs r_count_seeded_known_good: true (it governs that check only)"
            )


def derive_priority_class(pair: str) -> str:
    """R-114-5 / R-114-6 / R-114-8 / R-114-9 (owner): P1 = an English question -> English or first-class non-English evidence
    (en, ru, zh, es — R-114-8 moved en-en from P2 to P1); P2 = an English question -> any OTHER evidence (non-first-class
    languages, and und / mixed evidence, confirmed by R-114-9) AND a non-English question -> non-English evidence; P3 = a
    non-English question -> English evidence. ``pair`` = "<question language>-<evidence language>"."""
    q, d = pair.split("-", 1)
    if q == "en":
        return "P1" if d == "en" or d in P1_EVIDENCE_LANGUAGES else "P2"
    return "P3" if d == "en" else "P2"


def _check_priority_classes(m: Any) -> None:
    if not isinstance(m, dict) or not m:
        raise FlipRefused("priority_classes must be a JSON object pair -> class (non-empty)")
    for pair, cls in m.items():
        if not isinstance(pair, str) or not _PAIR_RE.match(pair):
            raise FlipRefused(f'priority_classes: malformed pair {pair!r} (want e.g. "en-ru")')
        if cls not in PRIORITY_CLASSES:
            raise FlipRefused(
                f"priority_classes[{pair!r}]: class must be one of {PRIORITY_CLASSES}, got {cls!r}"
            )
        want = derive_priority_class(pair)
        if cls != want:
            raise FlipRefused(
                f"priority_classes[{pair!r}] = {cls!r} disagrees with the R-114-5/6 derivation {want!r} (a mistyped "
                "class would silently re-weight every reading)"
            )


def _row_classes(params: Mapping[str, Any], rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """qid -> priority class through the PREREG's ``priority_classes``; REFUSES when the key is absent or a row's pair
    has no class (never a default: a new pair must be pre-registered)."""
    m = params.get("priority_classes")
    if m is None:
        raise FlipRefused(
            "flip-rule-params lacks priority_classes (the session-114 R-114-5/6 amendment) — every rule reads by class"
        )
    _check_priority_classes(m)
    out: dict[str, str] = {}
    missing: set[str] = set()
    for r in rows:
        pair = r.get("pair")
        if pair not in m:
            missing.add(str(pair))
            continue
        out[str(r["qid"])] = str(m[pair])
    if missing:
        raise FlipRefused(f"priority_classes has no class for capture pair(s) {sorted(missing)}")
    return out


# ---------------------------------------------------------------------------
# the grouped populations (R-114-4 / lane rule 25; the L-TX seam)
# ---------------------------------------------------------------------------


def identity_groups(units: list[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    """Every unit its own group — the population then equals all_judged (the known-worse of every grouping)."""
    return [[u] for u in units]


def _unit_doc(u: Mapping[str, Any], sha_of_doc: Mapping[str, str]) -> str:
    """The unit's document identity: its own ``doc_sha256`` if it carries one, else its ``doc`` path resolved through the
    manifest, else the ``doc`` string itself."""
    if u.get("doc_sha256"):
        return str(u["doc_sha256"])
    d = str(u.get("doc"))
    return sha_of_doc.get(d, d)


def _bound_groups(
    units: list[Mapping[str, Any]],
    key_of: Callable[[Mapping[str, Any]], str | None],
    doc_of: Callable[[Mapping[str, Any]], str],
) -> list[list[Mapping[str, Any]]]:
    """Bucket units by ``key_of`` (None = the unit's own group); a bucket holding two units of one document is DISSOLVED
    into singletons (D-7). Used ONLY by the REPORT-ONLY ``family_document_bound`` grouping (a document-level map cannot
    tell two passages of one document apart); the governed alignment grouping trusts its bridged map (round 3)."""
    buckets: dict[Any, list[Mapping[str, Any]]] = {}
    for i, u in enumerate(units):
        k = key_of(u)
        buckets.setdefault(("key", k) if k is not None else ("unit", i), []).append(u)
    out: list[list[Mapping[str, Any]]] = []
    for us in buckets.values():
        docs = [doc_of(u) for u in us]
        if len(set(docs)) < len(docs):
            out.extend([u] for u in us)
        else:
            out.append(us)
    return out


def family_document_bound_groups(
    units: list[Mapping[str, Any]],
    family_of_doc: Mapping[str, str],
    sha_of_doc: Mapping[str, str] | None = None,
) -> list[list[Mapping[str, Any]]]:
    """REPORT-ONLY population ``family_document_bound``: one group per translation FAMILY of the unit's document
    (``family_of_doc``: doc path or sha256 -> family id), EXCEPT that a family whose question carries two units in one
    document is not merged at all (``_bound_groups``). It merges only the Debian shape — one unit per family document."""
    shas = dict(sha_of_doc or {})

    def key(u: Mapping[str, Any]) -> str | None:
        d = str(u.get("doc"))
        fam = family_of_doc.get(d)
        if fam is None:
            fam = family_of_doc.get(_unit_doc(u, shas))
        return None if fam is None else str(fam)

    return _bound_groups(units, key, lambda u: _unit_doc(u, shas))


def family_document_bound_fn(
    family_of_doc: Mapping[str, str], sha_of_doc: Mapping[str, str] | None = None
) -> GroupFn:
    fam, shas = dict(family_of_doc), dict(sha_of_doc or {})
    return lambda units: family_document_bound_groups(units, fam, shas)


def alignment_groups(
    units: list[Mapping[str, Any]],
    rows_by_sha: Mapping[str, list[Mapping[str, Any]]],
    sha_of_doc: Mapping[str, str] | None = None,
) -> list[list[Mapping[str, Any]]]:
    """The GOVERNED ``family_collapsed`` population: lane L-TX's PER-PASSAGE alignment map. A relevant unit takes the
    ``group`` of the map row of its document (``doc_sha256``) whose span OVERLAPS the unit's span; two rows of DIFFERENT
    groups overlapping one unit REFUSE (ambiguous alignment); an unmapped unit is its own group.

    Session 114 round 3 (the L-TX branch review r2 MAJOR 1; controller's REVISED semantics): the map is TRUSTED — the
    generator (rp_family) joins a same-document atom to a group ONLY through a cross-document edge >= the alignment level,
    so every group is BRIDGED and two atoms of one document in one group are one passage split across chunks (the r2 rule
    that re-split them manufactured a LOSS: baseline A1+A2, arm B). There is therefore NO re-split here; the only reader-
    side guard is ``_check_bridged`` (a group whose rows all sit in ONE document has no bridge and refuses)."""
    shas = dict(sha_of_doc or {})
    buckets: dict[Any, list[Mapping[str, Any]]] = {}
    for i, u in enumerate(units):
        g = alignment_key(u, rows_by_sha, shas)
        buckets.setdefault(("group", g) if g is not None else ("unit", i), []).append(u)
    return list(buckets.values())


def alignment_key(
    u: Mapping[str, Any],
    rows_by_sha: Mapping[str, list[Mapping[str, Any]]],
    sha_of_doc: Mapping[str, str],
) -> str | None:
    """The unit's alignment group: the ``group`` of every row of its document whose span shares ANY character with the
    unit's span (half-open intervals: ``unit.start < row.end and row.start < unit.end`` — a touch at an endpoint is not
    an overlap). None = unmapped (no overlapping row). A unit overlapping rows of TWO OR MORE groups REFUSES."""
    sha = _unit_doc(u, sha_of_doc)
    cs, ce = int(u["char_start"]), int(u["char_end"])
    hits = {
        str(r["group"])
        for r in rows_by_sha.get(sha, [])
        if cs < int(r["char_end"]) and int(r["char_start"]) < ce
    }
    if len(hits) > 1:
        raise FlipRefused(
            f"--alignment-map: a relevant unit of {sha[:12]} [{cs}, {ce}) overlaps rows of {len(hits)} different "
            f"groups {sorted(hits)[:4]} — ambiguous alignment, refused"
        )
    return next(iter(hits)) if hits else None


def _check_bridged(rows_by_sha: Mapping[str, list[Mapping[str, Any]]]) -> None:
    """The pinned generator contract: map rows are FINE ATOMS, and two rows of one document share a group ONLY when the
    generator bridged them through a cross-document edge. So a group of >= 2 rows that ALL sit in one document is an
    UNBRIDGED same-document merge and REFUSES. A single-row group (an unaligned atom) is legitimate, and so is a group
    holding two rows of one document PLUS a row elsewhere (counted by the loader, never refused)."""
    rows_of: dict[str, list[str]] = {}
    for sha, rows in rows_by_sha.items():
        for r in rows:
            rows_of.setdefault(str(r["group"]), []).append(sha)
    unbridged = sorted(g for g, d in rows_of.items() if len(d) >= 2 and len(set(d)) == 1)
    if unbridged:
        raise FlipRefused(
            f"--alignment-map: {len(unbridged)} group(s) hold >= 2 rows all in ONE document (an unbridged same-document "
            f"merge, e.g. {unbridged[:3]}) — the generator joins atoms only through a cross-document edge; refused"
        )


def alignment_group_fn(
    rows_by_sha: Mapping[str, list[Mapping[str, Any]]], sha_of_doc: Mapping[str, str] | None = None
) -> GroupFn:
    _check_bridged(rows_by_sha)
    rows, shas = {k: list(v) for k, v in rows_by_sha.items()}, dict(sha_of_doc or {})
    return lambda units: alignment_groups(units, rows, shas)


_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def load_manifest_shas(manifest: Path) -> dict[str, str]:
    """The promoted manifest's ``files[].path`` -> ``sha256`` (the pack's units name documents by PATH)."""
    files = json.loads(manifest.read_text(encoding="utf-8")).get("files") or []
    return {str(f["path"]): str(f["sha256"]) for f in files if f.get("path") and f.get("sha256")}


ALIGNMENT_KEYS = ("doc_sha256", "char_start", "char_end", "group")


def load_alignment_map(path: Path) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """``--alignment-map`` (lane L-TX; format PINNED session 114): JSONL, one object per line
    ``{"doc_sha256": str, "char_start": int, "char_end": int, "group": str}`` — TEXT-FREE; spans in the same frame as
    the pack's judgments (the canonical text). Refuses a malformed row. Returns (doc sha256 -> rows, a report record)."""
    rows: dict[str, list[dict[str, Any]]] = {}
    n = 0
    for i, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError as exc:
            raise FlipRefused(f"--alignment-map {path}:{i}: not JSON ({exc})") from exc
        if not isinstance(r, dict) or set(r) != set(ALIGNMENT_KEYS):
            raise FlipRefused(f"--alignment-map {path}:{i}: want exactly the keys {ALIGNMENT_KEYS}")
        sha, cs, ce, g = r["doc_sha256"], r["char_start"], r["char_end"], r["group"]
        if not isinstance(sha, str) or not _SHA_RE.match(sha):
            raise FlipRefused(
                f"--alignment-map {path}:{i}: doc_sha256 must be lowercase sha256 hex"
            )
        if any(isinstance(x, bool) or not isinstance(x, int) for x in (cs, ce)) or not 0 <= cs < ce:
            raise FlipRefused(f"--alignment-map {path}:{i}: want ints 0 <= char_start < char_end")
        if not isinstance(g, str) or not g:
            raise FlipRefused(f"--alignment-map {path}:{i}: group must be a non-empty string")
        rows.setdefault(sha, []).append(r)
        n += 1
    if not n:
        raise FlipRefused(f"--alignment-map {path}: empty")
    per: dict[tuple[str, str], int] = {}
    for sha, v in rows.items():
        for r in v:
            per[(str(r["group"]), sha)] = per.get((str(r["group"]), sha), 0) + 1
    rec = {
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "rows": n,
        "docs": len(rows),
        "groups": len({r["group"] for v in rows.values() for r in v}),
        # groups holding >= 2 rows of ONE document (legitimate when bridged: a passage split across chunk atoms)
        "same_doc_rows_in_group": len({g for (g, _sha), k in per.items() if k >= 2}),
    }
    _check_bridged(rows)
    return rows, rec


def load_family_map(path: Path, manifest: Path) -> tuple[dict[str, str], dict[str, Any]]:
    """``path``: JSON ``{"families": {doc_sha256: family_id}}`` (or the bare mapping), TEXT-FREE. The pack's units name
    documents by PATH, so the sha256 is resolved through the promoted manifest (``files[].path`` / ``sha256``). Returns
    (doc -> family id, keyed by path AND sha256; a record for the report). Refuses a malformed map."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    fmap = raw.get("families") if isinstance(raw, dict) and "families" in raw else raw
    if not isinstance(fmap, dict) or not fmap:
        raise FlipRefused(
            f"--family-map {path}: want a non-empty JSON object doc_sha256 -> family id"
        )
    bad = [k for k in fmap if not isinstance(k, str) or not _SHA_RE.match(k)]
    if bad:
        raise FlipRefused(f"--family-map {path}: keys must be lowercase sha256 hex; bad {bad[:3]}")
    if any(not isinstance(v, str | int) or isinstance(v, bool) for v in fmap.values()):
        raise FlipRefused(f"--family-map {path}: family ids must be strings or ints")
    files = json.loads(manifest.read_text(encoding="utf-8")).get("files") or []
    out: dict[str, str] = {sha: str(f) for sha, f in fmap.items()}
    resolved = 0
    for f in files:
        sha = str(f.get("sha256", ""))
        if sha in fmap and f.get("path"):
            out[str(f["path"])] = str(fmap[sha])
            resolved += 1
    rec = {
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "manifest": str(manifest),
        "docs": len(fmap),
        "families": len({str(v) for v in fmap.values()}),
        "docs_resolved": resolved,
    }
    return out, rec


def sign_flip_null(k: int, threshold: int) -> float | None:
    """P(better - worse >= threshold) when each of ``k`` non-tied questions is + or - with probability 1/2."""
    if k <= 0:
        return None
    hits = sum(math.comb(k, b) for b in range(k + 1) if 2 * b - k >= threshold)
    return hits / 2**k


def _rng(tag: str, qid: str) -> random.Random:
    return random.Random(int(hashlib.sha256(f"{tag}|{qid}".encode()).hexdigest()[:16], 16))


def extra_selections(
    arm_record: Mapping[str, Any], sel: Mapping[str, list[str]], qid: str
) -> dict[str, list[str]]:
    """headN (N = |docfirst38| = min(eligible, 38): the same passage count in rerank order), randN (N random >= tau
    members, seeded by qid — the R-SEL known-worse), fusedN (the first N of the WIRE order — no reranker)."""
    tau = float(arm_record["tau"])
    eligible = [str(c) for c, s in arm_record["reranked"] if float(s) >= tau]
    n = len(sel["docfirst38"])
    rand = _rng("randN", qid).sample(eligible, n) if len(eligible) > n else list(eligible)
    return {
        "headN": eligible[:n],
        "randN": rand,
        "fusedN": [str(c) for c in arm_record["wire"][:n]],
    }


def _is_enru(row: Mapping[str, Any]) -> bool:
    """The en/ru cell by its STRATUM STAMP (``_stratum`` sets it), never by pair membership (branch review r1 MINOR 2): the
    session-114 ``enru`` round or a W9-F stratum (session 133, PLAN-W9F43 S1 (a)) — so a W9-F reading's en/ru cell is its
    governed questions, and a Rev 2 reading (pilot + enru) is unchanged."""
    return row.get("stratum") in EN_RU_STRATA


def is_active(arm_record: Mapping[str, Any], ceiling: int = CEILING) -> bool:
    """R-SEL's ACTIVE subset: more >= tau candidates than the ceiling (else document_first == head, by construction)."""
    tau = float(arm_record["tau"])
    return sum(1 for _c, s in arm_record["reranked"] if float(s) >= tau) > ceiling


def is_movable(arm_record: Mapping[str, Any], keep_top: int = KEEP_TOP) -> bool:
    """R-COUNT's MOVABLE subset (R3.9 A3): more >= tau candidates than the 12-passage head, so headN differs from head12
    (the R-SEL ``is_active`` analogue at the count lever's own boundary)."""
    tau = float(arm_record["tau"])
    return sum(1 for _c, s in arm_record["reranked"] if float(s) >= tau) > keep_top


def n_movable_capture(rows: Iterable[Mapping[str, Any]], strata: Iterable[str] | None) -> int:
    """R3.9: R-COUNT's movable count on the LABEL-FREE capture — the questions of the governed ``strata`` (None = every
    stratum, Rev 2) whose arm U passes ``is_movable``. ONE function for the reader's ``r_count_n_movable_min`` check and
    pincheck's comparison (PLAN-W9F43 S1 (c) / (d)), so the two can never count different classes."""
    gov = None if strata is None else set(strata)
    return sum(
        1
        for r in rows
        if (gov is None or r.get("stratum") in gov)
        and "U" in r["arms"]
        and is_movable(r["arms"]["U"])
    )


def apply_second_grade(
    pack: Mapping[str, Mapping[str, Any]], params: Mapping[str, Any]
) -> Mapping[str, Mapping[str, Any]]:
    """R3.9 A1: with ``r_second_grade_min`` every grade >= 2 judgment must carry a blind ``second_grade``, and its grade
    becomes the MIN of the two. A missing OR unreadable (null, non-integer, bool) second grade REFUSES by name — never
    silently the first grade, never a TypeError. Absent key: unchanged."""
    if not params.get("r_second_grade_min"):
        return pack
    out: dict[str, Any] = {}
    bad: list[str] = []
    for qid, item in pack.items():
        judgments = []
        for j in item.get("judgments", []):
            g = int(j.get("grade", 0))
            if g >= 2:
                sg = j.get("second_grade")
                if isinstance(sg, bool) or not isinstance(sg, int):
                    bad.append(str(qid))
                    continue
                g = min(g, sg)
            judgments.append({**j, "grade": g})
        out[qid] = {**item, "judgments": judgments}
    if bad:
        raise FlipRefused(
            f"r_second_grade_min: {len(bad)} grade >= 2 judgment(s) on {len(set(bad))} question(s) carry no readable "
            f"second_grade (first question {sorted(bad)[0]}) — A1 needs an integer blind second grade on every one"
        )
    return out


def drop_unanchored(
    rows: list[Mapping[str, Any]], pack: Mapping[str, Mapping[str, Any]], params: Mapping[str, Any]
) -> tuple[list[Mapping[str, Any]], dict[str, Any] | None]:
    """R3.9 A2: with ``r_unanchored_exclude`` a question with no grade >= 2 unit in a GATED population (on_pair or
    all_judged) leaves every rule's population; returned as ``{"n", "ids"}``. Absent key: (rows, None)."""
    if not params.get("r_unanchored_exclude"):
        return rows, None
    kept, gone = [], []
    for r in rows:
        item = pack.get(str(r["qid"]))
        anchored = item is not None and all(relevant_units(item, population=p) for p in POPULATIONS)
        (kept if anchored else gone).append(r)
    return kept, {"n": len(gone), "ids": sorted(str(r["qid"]) for r in gone)}


def _count_floor_params(
    params: Mapping[str, Any], rows: list[Mapping[str, Any]], qids: list[str]
) -> tuple[Mapping[str, Any], dict[str, Any] | None]:
    """R3.9 A3: R-COUNT's floors over the MOVABLE governed questions: all_judged max(net_min_all_judged,
    ceil(F x n_movable)), on_pair max(net_min_on_pair, ceil(F x n_movable / 2)). Never lowers a pre-registered floor."""
    frac = params.get(R39_FLOOR_KEY)
    if frac is None:
        return params, None
    by_q = {str(r["qid"]): r for r in rows}
    n_mov = sum(1 for q in qids if "U" in by_q[q]["arms"] and is_movable(by_q[q]["arms"]["U"]))
    aj = max(int(params["net_min_all_judged"]), math.ceil(float(frac) * n_mov))
    op = max(int(params["net_min_on_pair"]), math.ceil(float(frac) * n_mov / 2))
    floors: dict[str, Any] = {
        "n_movable": n_mov,
        "floor_frac": frac,
        "all_judged": aj,
        "on_pair": op,
    }
    if R39_MOVABLE_MIN_KEY in params:
        floors["n_movable_min"] = int(params[R39_MOVABLE_MIN_KEY])
    return {**params, "net_min_all_judged": aj, "net_min_on_pair": op}, floors


def _doc_order_positions(
    arm_record: Mapping[str, Any], chunks: Mapping[str, Mapping[str, Any]]
) -> list[str]:
    from km.retrieval.selection import admission_order
    from km.retrieval.types import RerankedCandidate

    tau = float(arm_record["tau"])
    cands = [
        RerankedCandidate(chunk_id=UUID(str(c)), rerank_score=float(s))
        for c, s in arm_record["reranked"]
    ]
    doc_of = {
        UUID(str(c)): UUID(str(chunks[str(c)]["doc_id"]))
        for c, s in arm_record["reranked"]
        if float(s) >= tau
    }
    return [str(c) for c in admission_order(cands, tau=tau, doc_of=doc_of).order]


def classify_worse(
    row: Mapping[str, Any],
    a_arm: str,
    a_ids: list[str],
    b_ids: list[str],
    units: list[Mapping[str, Any]],
    *,
    b_arm: str | None = None,
) -> list[str]:
    """Classes of the relevant units B's selection hits and A's misses, by where they sit in arm A:
    LEFT_POOL (no covering chunk in A's rerank pool), BELOW_TAU, DOC_ORDER (>= tau, inside the ceiling in rerank order
    but past it in the document-first admission order), DISPLACED (>= tau, outside A's selection otherwise); plus
    NEWCOMER when A's selection holds a chunk absent from B's rerank pool (it entered through A's own slot)."""
    ch = row["chunks"]
    arec = row["arms"][a_arm]
    tau = float(arec["tau"])
    score = {str(c): float(s) for c, s in arec["reranked"]}
    eligible = [c for c, s in score.items() if s >= tau]
    a_c = [ch[c] for c in a_ids if c in ch]
    out: set[str] = set()
    order: list[str] | None = None
    for u in units:
        if not any(_overlaps(ch[c], u) for c in b_ids if c in ch) or any(
            _overlaps(c, u) for c in a_c
        ):
            continue
        cover = [c for c in score if c in ch and _overlaps(ch[c], u)]
        if not cover:
            out.add("LEFT_POOL")
            continue
        best = max(cover, key=lambda c: score[c])
        if score[best] < tau:
            out.add("BELOW_TAU")
            continue
        if order is None:
            order = _doc_order_positions(arec, ch)
        if eligible.index(best) < CEILING <= order.index(best):
            out.add("DOC_ORDER")
        else:
            out.add("DISPLACED")
    if out and b_arm is not None and b_arm in row["arms"]:
        b_pool = {str(c) for c, _s in row["arms"][b_arm]["reranked"]}
        if any(c not in b_pool for c in a_ids):
            out.add("NEWCOMER")
    return sorted(out)


def read_selections(params: Mapping[str, Any], *, sel_arm: str = "U") -> set[tuple[str, str]]:
    """Every (arm, selection) some rule reads — the set a design-B labelling pool must cover (an un-pooled one reads
    UNREADABLE, never report-only)."""
    out = {
        ("U", "head12"), ("T10", "head12"), ("U", "ushuf12"), ("d25", "head12"),
        (sel_arm, "docfirst38"), (sel_arm, "head12"), (sel_arm, "headN"), (sel_arm, "randN"),
        ("U", "headN"), ("U", "fusedN"),
    }  # fmt: skip
    base = str(params["r_llmk_base_arm"])
    out.add((base, "head12"))
    sec_t, sec_b = (
        params.get("r_llmk_secondary_arm_template"),
        params.get("r_llmk_secondary_base_arm"),
    )
    if sec_t and sec_b:
        out.add((str(sec_b), "head12"))
        for n in params["r_llmk_grid"]:
            out.add((str(sec_t).format(N=n), "head12"))
    for n in params["r_llmk_grid"]:
        out.add((str(params["r_llmk_arm_template"]).format(N=n), "head12"))
        for t in params["r_llmk_known_worse_templates"]:
            out.add((str(t).format(N=n), "head12"))
    return out


# ---------------------------------------------------------------------------
# the reading
# ---------------------------------------------------------------------------


def _sels(rows: list[Mapping[str, Any]]) -> dict[str, dict[str, dict[str, list[str]]]]:
    out: dict[str, dict[str, dict[str, list[str]]]] = {}
    for row in rows:
        q = str(row["qid"])
        out[q] = {}
        for arm, rec in row["arms"].items():
            s = select(rec, row["chunks"], qid=q, arm=arm, keep_top=KEEP_TOP, ceiling=CEILING)
            out[q][arm] = {**s, **extra_selections(rec, s, q)}
    return out


def _identity(arm_record: Mapping[str, Any]) -> str | None:
    ident = arm_record.get("identity")
    if ident is None:
        return None
    if isinstance(ident, str):
        try:
            ident = json.loads(ident)
        except json.JSONDecodeError:
            return ident
    if isinstance(
        ident, dict
    ):  # tau is compared on its own line; the identity is the serve / template / mode
        ident = {k: v for k, v in ident.items() if k != "tau"}
    return json.dumps(ident, sort_keys=True)


def cross_config(
    by_q: Mapping[str, Mapping[str, Any]], a_arm: str, b_arm: str, qids: Iterable[str]
) -> list[tuple[str, str]]:
    """(qid, "cross-tau" | "cross-identity") wherever the two arm records of a contrast were reranked under a different
    tau or a different rerank identity (branch review r2 MINOR 2: R-113-9 raised the shipped Qwen3 tau 0.10 -> 0.50, so a
    frozen 0.10 capture and a 0.50 capture must never meet inside one contrast)."""
    out: list[tuple[str, str]] = []
    for q in qids:
        ra, rb = by_q[q]["arms"][a_arm], by_q[q]["arms"][b_arm]
        if float(ra["tau"]) != float(rb["tau"]):
            out.append((q, "cross-tau"))
            continue
        ia, ib = _identity(ra), _identity(rb)
        if ia is not None and ib is not None and ia != ib:
            out.append((q, "cross-identity"))
    return out


def _unreadable_contrast(qs: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "n": 0,
        "unreadable": qs,
        **extra,
        "better": 0,
        "worse": 0,
        "equal": 0,
        "better_ids": [],
        "worse_ids": [],
        "worse_classes": {},
        "net": 0,
        "non_tied": 0,
    }


def _hit(sel: list[str], unit: Mapping[str, Any], chunks: Mapping[str, Mapping[str, Any]]) -> bool:
    return any(_overlaps(chunks[c], unit) for c in sel if c in chunks)


def _group_band(
    qid: str,
    selected: list[str],
    groups: list[list[Mapping[str, Any]]],
    chunks: Mapping[str, Mapping[str, Any]],
    judged: set[tuple[str, str]],
) -> dict[str, Any]:
    """rp_readings.recall_band over GROUPS (a group is hit when any member unit is): the same band semantics — exact is
    None wherever a selected chunk is unjudged, and n = 0 reads None (never scored as zero)."""
    hits = sum(1 for g in groups if any(_hit(selected, u, chunks) for u in g))
    unjudged = sum(1 for c in selected if (qid, c) not in judged)
    n = len(groups)
    lower = hits / n if n else None
    return {
        "n_relevant": n,
        "hits": hits,
        "n_selected": len(selected),
        "unjudged_selected": unjudged,
        "lower": lower,
        "upper": min(n, hits + unjudged) / n if n else None,
        "exact": lower if unjudged == 0 else None,
    }


def _contrast(
    rows: list[Mapping[str, Any]],
    sels: Mapping[str, Mapping[str, Mapping[str, list[str]]]],
    pack: Mapping[str, Mapping[str, Any]],
    judged: set[tuple[str, str]],
    a: tuple[str, str],
    b: tuple[str, str],
    *,
    population: str,
    qids: Iterable[str],
    groupings: Mapping[str, GroupFn] | None = None,
) -> dict[str, Any]:
    """One contrast over ``qids`` in one population: ``on_pair`` / ``all_judged`` (rp_readings), or a GROUPED population
    (GROUPED_POPULATIONS: the all_judged units grouped by ``groupings[population]``; without one the population is
    UNREADABLE — ``no_grouping_map`` — and never silently all_judged)."""
    qs = [q for q in qids]
    by_q = {str(r["qid"]): r for r in rows}
    missing = sorted({arm for arm, _s in (a, b) for q in qs if arm not in by_q[q]["arms"]})
    mismatch = [] if missing else cross_config(by_q, a[0], b[0], qs)
    if missing or mismatch:
        return _unreadable_contrast(
            qs,
            **({"missing_arms": missing} if missing else {}),
            **(
                {
                    "refused": sorted({m for _q, m in mismatch}),
                    "refused_ids": [q for q, _m in mismatch],
                }
                if mismatch
                else {}
            ),
        )  # fmt: skip
    collapsed = population in GROUPED_POPULATIONS
    group_fn = (groupings or {}).get(population)
    if collapsed and group_fn is None:
        return _unreadable_contrast(qs, no_grouping_map=True)
    ab, bb, classes = {}, {}, {}
    for q in qs:
        row = by_q[q]
        sa, sb = sels[q][a[0]][a[1]], sels[q][b[0]][b[1]]
        if collapsed:
            assert group_fn is not None
            units = relevant_units(pack[q], population="all_judged") if q in pack else []
            groups = group_fn(units)
            ab[q] = _group_band(q, sa, groups, row["chunks"], judged)
            bb[q] = _group_band(q, sb, groups, row["chunks"], judged)
            # classify only the units of the GROUPS B hits and A misses (a unit A misses inside a group A still hits is
            # not a loss of this population)
            lost = [
                u
                for g in groups
                if any(_hit(sb, u, row["chunks"]) for u in g)
                and not any(_hit(sa, u, row["chunks"]) for u in g)
                for u in g
            ]
            classes[q] = (lost, row)
        else:
            units = relevant_units(pack[q], population=population) if q in pack else []
            ab[q] = recall_band(q, sa, units, row["chunks"], judged)
            bb[q] = recall_band(q, sb, units, row["chunks"], judged)
            classes[q] = (units, row)
    cmp = compare(ab, bb, qs)
    cmp["worse_classes"] = {
        q: classify_worse(
            classes[q][1], a[0], sels[q][a[0]][a[1]], sels[q][b[0]][b[1]], classes[q][0], b_arm=b[0]
        )
        for q in cmp["worse_ids"]
    }
    cmp["net"] = cmp["better"] - cmp["worse"]
    k = cmp["better"] + cmp["worse"]
    cmp["non_tied"] = k
    return cmp


def _thresholds(params: Mapping[str, Any]) -> dict[str, int]:
    aj = int(params["net_min_all_judged"])
    return {
        "all_judged": aj,
        "on_pair": int(params["net_min_on_pair"]),
        FAMILY_COLLAPSED: int(params.get("net_min_family_collapsed", aj)),
        FAMILY_DOCUMENT_BOUND: aj,  # report-only: printed beside the null, never gates
    }


def _terms(
    per_pop: Mapping[str, Mapping[str, Any]],
    params: Mapping[str, Any],
    lever_classes: tuple[str, ...],
    populations: tuple[str, ...] = POPULATIONS,
) -> dict[str, Any]:
    thr = _thresholds(params)
    readable = all(not per_pop[p]["unreadable"] for p in populations)
    direction = readable and all(per_pop[p]["net"] >= thr[p] for p in populations)
    lever_worse = {
        p: sum(1 for c in per_pop[p]["worse_classes"].values() if set(c) & set(lever_classes))
        for p in populations
    }
    worse_ok = all(
        lever_worse[p] <= int(params["lever_class_worse_max"])
        and lever_worse[p] < max(per_pop[p]["better"], 1)
        for p in populations
    )
    return {
        "readable": readable,
        "direction": direction,
        "null_p_net_ge_threshold": {
            p: sign_flip_null(per_pop[p]["non_tied"], thr[p]) for p in populations
        },
        "lever_class_worse": lever_worse,
        "worse_set_holds": worse_ok,
    }


def _pack_view(contrast: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "n",
        "better",
        "worse",
        "equal",
        "net",
        "non_tied",
        "better_ids",
        "worse_ids",
        "worse_classes",
        "unreadable",
        "missing_arms",
        "refused",
        "refused_ids",
        "no_grouping_map",
        "no_control_question",
        "control_absent_from_capture",
    )
    return {k: contrast[k] for k in keys if k in contrast}


CHAIN_LINKS = ("P1", "P1+P2", "P1+P2+P3")
#: the GATED links: a higher-class loss is never bought by a lower-class gain. The last link (= the pooled net) is PRINTED
#: only — F2: "the pooled net stays printed, report-only" — so a P3 loss carried by a higher-class gain is not blocked here
#: (R-114-5/6 forbid only the reverse trade)
GATED_CHAIN_LINKS = ("P1", "P1+P2")


def _class_cells(
    rows: list[Mapping[str, Any]],
    sels: Any,
    pack: Mapping[str, Any],
    judged: set[tuple[str, str]],
    contrasts: Mapping[str, tuple[tuple[str, str], tuple[str, str]]],
    qids: list[str],
    qclass: Mapping[str, str],
    populations: tuple[str, ...],
    groupings: Mapping[str, GroupFn] | None,
) -> dict[str, dict[str, dict[str, dict[str, Any]]]]:
    """class -> contrast -> population -> the raw contrast over the class's questions (classes with no question are
    absent; P1 first)."""
    out: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
    for cls in PRIORITY_CLASSES:
        qs = [q for q in qids if qclass[q] == cls]
        if qs:
            out[cls] = {
                c: {
                    p: _contrast(
                        rows, sels, pack, judged, a, b, population=p, qids=qs, groupings=groupings
                    )
                    for p in populations
                }
                for c, (a, b) in contrasts.items()
            }
    return out


def _chain(
    cells: Mapping[str, Mapping[str, Mapping[str, Mapping[str, Any]]]], cname: str, population: str
) -> dict[str, int | None]:
    """The CLASS CHAIN (R-114-5/6: a higher-class loss is never offset by a lower-class gain): link k = the net summed over
    the classes P1..Pk. Every link must be >= 0, so a P1 loss can never be bought by P2/P3 gains nor a P2 loss by P3 gains,
    while a higher-class gain MAY carry a lower-class loss. An absent class contributes 0; an unreadable class cell makes
    its link and every later one None. Only GATED_CHAIN_LINKS are read; the last link equals the pooled net and is
    printed report-only."""
    out: dict[str, int | None] = {}
    total: int | None = 0
    for cls, link in zip(PRIORITY_CLASSES, CHAIN_LINKS, strict=True):
        cell = cells.get(cls, {}).get(cname, {}).get(population)
        if total is not None and cell is not None:
            total = None if cell["unreadable"] else total + int(cell["net"])
        out[link] = total
    return out


def _chain_failures(chains: Mapping[str, Mapping[str, Mapping[str, int | None]]]) -> list[str]:
    """Every failing GATED link, P1 first (then P1+P2), contrast and population named."""
    out: list[str] = []
    for link in GATED_CHAIN_LINKS:
        for c, per_pop in chains.items():
            for p, ch in per_pop.items():
                v = ch[link]
                if v is not None and v < 0:
                    out.append(f"{link} net {v} < 0 ({c}, {p})")
    return out


def _rule(
    name: str,
    rows: list[Mapping[str, Any]],
    sels: Any,
    pack: Mapping[str, Any],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    *,
    contrasts: Mapping[str, tuple[tuple[str, str], tuple[str, str]]],
    primary: tuple[str, ...],
    known_worse: Mapping[str, tuple[tuple[str, str], tuple[str, str]]],
    lever_classes: tuple[str, ...],
    qids: list[str],
    enru_required: bool,
    qclass: Mapping[str, str],
    report_only: Mapping[str, tuple[tuple[str, str], tuple[str, str]]] | None = None,
    populations: tuple[str, ...] = POPULATIONS,
    report_populations: tuple[str, ...] = (),
    groupings: Mapping[str, GroupFn] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rule": name,
        "questions": len(qids),
        "lever_classes": list(lever_classes),
        "populations": list(populations),
        "report_only_populations": list(report_populations),
        "class_order": list(PRIORITY_CLASSES),
    }

    def con(a: tuple[str, str], b: tuple[str, str], p: str, qs: list[str]) -> dict[str, Any]:
        return _contrast(rows, sels, pack, judged, a, b, population=p, qids=qs, groupings=groupings)

    read: dict[str, dict[str, dict[str, Any]]] = {}
    for cname, (a, b) in {**contrasts, **known_worse}.items():
        read[cname] = {p: con(a, b, p, qids) for p in populations}
    out["contrasts"] = {c: {p: _pack_view(read[c][p]) for p in populations} for c in read}
    if report_populations:
        out["report_only_population_contrasts"] = {
            p: {c: _pack_view(con(*contrasts[c], p, qids)) for c in primary}
            for p in report_populations
        }
    if report_only:
        out["report_only_contrasts"] = {
            c: {p: _pack_view(con(a, b, p, qids)) for p in populations}
            for c, (a, b) in report_only.items()
        }
    terms = {c: _terms(read[c], params, lever_classes, populations) for c in contrasts}
    out["terms"] = terms
    # BY PRIORITY CLASS (R-114-5/6), every question of the rule, P1 first — printed for every rule
    pops_all = populations + report_populations
    cells_all = _class_cells(
        rows,
        sels,
        pack,
        judged,
        {c: contrasts[c] for c in primary},
        qids,
        qclass,
        pops_all,
        groupings,
    )
    out["by_class"] = {
        cls: {c: {p: _pack_view(v[c][p]) for p in pops_all} for c in v}
        for cls, v in cells_all.items()
    }
    stratum_of = {str(r["qid"]): str(r.get("stratum")) for r in rows}
    by_stratum_q: dict[str, list[str]] = {}
    for q in qids:
        by_stratum_q.setdefault(stratum_of[q], []).append(q)
    # per stratum (branch review r2): the pilot is read at its capture's tau (0.10), the en/ru round at ITS capture's tau
    out["by_stratum"] = {
        st: {c: {p: _pack_view(con(*contrasts[c], p, qs)) for p in populations} for c in primary}
        for st, qs in sorted(by_stratum_q.items())
    }
    kw_terms = {c: _terms(read[c], params, lever_classes, populations) for c in known_worse}
    out["known_worse_terms"] = kw_terms
    by_q = {str(r["qid"]): r for r in rows}
    enru = [q for q in qids if _is_enru(by_q[q])]
    reasons: list[str] = []
    why: list[str] = []
    if enru_required:
        if not enru:
            reasons.append(
                "no en/ru cell in the population (UNREADABLE until the en/ru round is folded)"
            )
        else:
            prim = {c: contrasts[c] for c in primary}
            pooled = {c: {p: con(*prim[c], p, enru) for p in populations} for c in prim}
            out["enru_cell"] = {
                c: {p: _pack_view(pooled[c][p]) for p in populations} for c in pooled
            }
            out["enru_pooled_net_report_only"] = {
                c: {p: pooled[c][p]["net"] for p in populations} for c in pooled
            }
            cells = _class_cells(
                rows, sels, pack, judged, prim, enru, qclass, populations, groupings
            )
            out["enru_by_class"] = {
                cls: {c: {p: _pack_view(v[c][p]) for p in populations} for c in v}
                for cls, v in cells.items()
            }
            if "P1" not in cells:
                reasons.append(
                    "no P1 question (en -> en/ru/zh/es) in the en/ru cell — the P1 term cannot be read (R-114-5/6/8)"
                )
            else:
                # P1 HARM READ FIRST: the lever-class worse count of the P1 cell, printed before any pooled figure
                out["enru_p1_lever_class_worse"] = {
                    c: _terms(cells["P1"][c], params, lever_classes, populations)[
                        "lever_class_worse"
                    ]
                    for c in prim
                }
            if any(v[c][p]["unreadable"] for v in cells.values() for c in v for p in populations):
                reasons.append("en/ru cell has unreadable questions")
            chains = {c: {p: _chain(cells, c, p) for p in populations} for c in prim}
            out["enru_class_chain"] = chains
            p1_links = [chains[c][p]["P1"] for c in prim for p in populations]
            # MINOR 1: None (not True) when the P1 cell is absent or any P1 link is unreadable
            out["enru_p1_net_ge_0"] = (
                None
                if "P1" not in cells or any(v is None for v in p1_links)
                else all(v >= 0 for v in p1_links if v is not None)
            )
            fails = _chain_failures(chains)
            out["enru_class_chain_holds"] = "P1" in cells and not fails
            why.extend(fails)
    unread = [c for c in contrasts if not terms[c]["readable"]] + [
        c for c in known_worse if not kw_terms[c]["readable"]
    ]
    if unread:
        reasons.append(f"unreadable contrast(s): {unread}")
    refused = sorted({m for c in read for p in populations for m in read[c][p].get("refused", [])})
    if refused:
        reasons.append(
            f"REFUSED {refused}: a contrast's two arm records differ in tau / rerank identity"
        )
    if any(read[c][p].get("no_grouping_map") for c in read for p in populations):
        reasons.append(
            f"the {FAMILY_COLLAPSED} population is required and no --alignment-map grouping was given"
        )
    if reasons:
        out["reading"] = "UNREADABLE"
        out["unreadable_reasons"] = reasons
        return out
    for c in primary:
        if not terms[c]["direction"]:
            why.append(f"direction fails ({c})")
        if not terms[c]["worse_set_holds"]:
            why.append(f"worse-set fails ({c}): lever-class worse {terms[c]['lever_class_worse']}")
    recommend = not why
    discriminating = not any(
        kw_terms[c]["direction"] and kw_terms[c]["worse_set_holds"] for c in known_worse
    )
    out["known_worse_fails_the_rule"] = discriminating
    if not discriminating:
        why.append("NOT DISCRIMINATING: a known-worse contrast satisfies the rule")
    out["why"] = why
    out["reading"] = "flip-recommended" if (recommend and discriminating) else "no-flip"
    return out


def select_llmk_n(
    rows: list[Mapping[str, Any]],
    sels: Any,
    pack: Mapping[str, Any],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    *,
    qclass: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """R-LLMK's pilot argmax: SAME-cell all_judged net vs the base, ties -> smaller. Since session 114 (R-114-4: the leg is
    LIVE at N = 5; fold F3) a PREREG ``r_llmk_fixed_n`` GOVERNS and this argmax is REPORT-ONLY; with ``qclass`` the grid
    is also printed by priority class over every pilot question (report-only)."""
    base = str(params["r_llmk_base_arm"])
    same = [str(r["qid"]) for r in rows if r.get("pair") in SAME_PAIRS and not _is_enru(r)]
    by_n: dict[str, Any] = {}
    by_class: dict[str, Any] = {}
    for n in params["r_llmk_grid"]:
        arm = str(params["r_llmk_arm_template"]).format(N=n)
        c = _contrast(
            rows,
            sels,
            pack,
            judged,
            (arm, "head12"),
            (base, "head12"),
            population="all_judged",
            qids=same,
        )
        by_n[str(n)] = _pack_view(c)
        if qclass is not None:
            pilot = [str(r["qid"]) for r in rows if not _is_enru(r)]
            cells = _class_cells(
                rows, sels, pack, judged, {"LLMK_vs_base": ((arm, "head12"), (base, "head12"))},
                pilot, qclass, ("all_judged",), None,
            )  # fmt: skip
            by_class[str(n)] = {
                cls: _pack_view(v["LLMK_vs_base"]["all_judged"]) for cls, v in cells.items()
            }
    readable = {n: v for n, v in by_n.items() if not v["unreadable"]}
    chosen = min(readable, key=lambda n: (-readable[n]["net"], int(n))) if readable else None
    out: dict[str, Any] = {
        "same_questions": len(same),
        "by_n": by_n,
        "chosen_n": None if chosen is None else int(chosen),
    }
    if qclass is not None:
        out["by_n_by_class_report_only"] = by_class
    return out


def _llmk_reading(
    rows: list[Mapping[str, Any]],
    sels: Any,
    pack: Mapping[str, Any],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    *,
    enru: list[str],
    qclass: Mapping[str, str],
    n_read: int,
    pilot_argmax: int | None,
    groupings: Mapping[str, GroupFn] | None,
) -> dict[str, Any]:
    """R-LLMK as a KEEP/REVERT reading of a LIVE lever (R-114-4; SESSION-PLAN §5 F2/F3/F5):
    REVERT-recommended  a P1 revert trigger (P1 net < 0 in any governed population; P1 lever-class worse > P1 better) or
                        P1+P2 net < 0 (a P2 loss not bought by a higher class, e.g. bought only with P3 gains). Read on
                        whatever is READABLE, before anything else, and never gated by the harm probe (an observed loss is
                        evidence whether or not the harm probe registers one).
    KEEP-with-evidence  no trigger, everything readable, and every term holds: SAME-cell direction + worse-set, CROSS harm
                        per class (separate caps), the class chain over the en/ru stratum, every known-worse beaten, every
                        harm line demonstrable.
    KEEP-NO-EVIDENCE    no trigger, and the reading is UNREADABLE / a harm line "not demonstrated" / struck by a known-worse
                        (non-discriminating) / a term fails without a trigger — labelled, the basis listed (the ledger
                        records it; owner R-114-4 turned the leg on AHEAD of evidence)."""
    base = str(params["r_llmk_base_arm"])
    arm = str(params["r_llmk_arm_template"]).format(N=n_read)
    fc_required = params.get("r_llmk_family_collapsed", "required") == "required"
    pops = (*POPULATIONS, FAMILY_COLLAPSED) if fc_required else POPULATIONS
    # report-only: the document-level family grouping always; the alignment grouping when the PREREG says report-only
    rep_pops: tuple[str, ...] = (
        (FAMILY_DOCUMENT_BOUND,) if fc_required else (FAMILY_COLLAPSED, FAMILY_DOCUMENT_BOUND)
    )
    by_q = {str(r["qid"]): r for r in rows}

    def is_same(q: str) -> bool:
        a, _, b = str(by_q[q].get("pair")).partition("-")
        return a == b

    same = [q for q in enru if is_same(q)]
    cross = [q for q in enru if not is_same(q)]
    contrast = {"LLMK_vs_base": ((arm, "head12"), (base, "head12"))}
    common = dict(
        primary=("LLMK_vs_base",), known_worse={}, lever_classes=("LEFT_POOL", "NEWCOMER"),
        enru_required=False, qclass=qclass, populations=pops, report_populations=rep_pops, groupings=groupings,
    )  # fmt: skip
    r_same = _rule(
        "R-LLMK-same", rows, sels, pack, judged, params, contrasts=contrast, qids=same, **common
    )
    cross_by_class = {
        cls: _rule(
            f"R-LLMK-cross-{cls}",
            rows,
            sels,
            pack,
            judged,
            params,
            contrasts=contrast,
            qids=qs,
            **common,
        )
        for cls in PRIORITY_CLASSES
        if (qs := [q for q in cross if qclass[q] == cls])
    }
    cells = _class_cells(rows, sels, pack, judged, contrast, enru, qclass, pops, groupings)
    # NIT 3: the report-only populations are printed by class for R-LLMK itself too (not only inside same / cross)
    rep_cells = _class_cells(rows, sels, pack, judged, contrast, enru, qclass, rep_pops, groupings)
    chains = {p: _chain(cells, "LLMK_vs_base", p) for p in pops}
    kws = {
        f"KW_{t.format(N=n_read)}": (t.format(N=n_read), "head12")
        for t in params["r_llmk_known_worse_templates"]
    }

    # R-114-7 / D-10 (r4 fold-verify MAJOR 1): a question is EXCLUDED from a known-worse / harm-probe contrast when EITHER
    # arm of that contrast (the lever side too) FELL OPEN — read from the capture's RECORDED flag
    # ``keyword_llm_fallback:<kind>:<failure>`` (rp_arms_kw: llmk / llmkx / kwrand / kflat; rp_arms_en: kwrandx), kind =
    # the arm name's kind, lowercased (``fall_open_kind``) — or when the control arm is ABSENT from the capture. Excluded ids
    # are NAMED per side. A control whose pool EQUALS the base's but did NOT fall open RAN and found nothing: it stays IN
    # (``equals_base`` is a REPORT-ONLY census, never an exclusion).
    def control_split(
        ctrl: str, lever: str | None, qs: list[str]
    ) -> tuple[list[str], dict[str, Any]]:
        kept: list[str] = []
        absent: list[str] = []
        fo_lever: list[str] = []
        fo_ctrl: list[str] = []
        equals_base: list[str] = []
        for q in qs:
            row = by_q[q]
            arms_q = row["arms"]
            if ctrl not in arms_q:
                absent.append(q)
                continue
            lever_fo = lever is not None and fell_open(row, lever)
            ctrl_fo = fell_open(row, ctrl)
            if lever_fo:
                fo_lever.append(q)
            if ctrl_fo:
                fo_ctrl.append(q)
            if (
                base in arms_q
                and list(arms_q[ctrl]["wire"]) == list(arms_q[base]["wire"])
                and sels[q][ctrl]["head12"] == sels[q][base]["head12"]
            ):
                equals_base.append(q)
            if not (lever_fo or ctrl_fo):
                kept.append(q)
        return kept, {
            "absent": absent,
            "fall_open": {"lever": fo_lever, "control": fo_ctrl},
            "equals_base_report_only": equals_base,
        }

    beats: dict[str, Any] = {}
    control_excluded: dict[str, Any] = {}
    for k, kw_a in kws.items():
        kept, excl = control_split(kw_a[0], arm, enru)
        control_excluded[k] = excl
        why_none = (
            {"control_absent_from_capture": True}
            if len(excl["absent"]) == len(enru)
            else {"no_control_question": True}
        )
        beats[k] = {
            p: _pack_view(_contrast(rows, sels, pack, judged, (arm, "head12"), kw_a, population=p,
                                    qids=kept, groupings=groupings))
            if kept else _pack_view(_unreadable_contrast(enru, **why_none))
            for p in pops
        }  # fmt: skip
    # the HARM clause is readable only where the harm probe (r_llmk_harm_probe_template) registers worse > 0 in that class
    # (all_judged) — now per (cell, PRIORITY class): "same:P2", "cross:P1", "cross:P3"
    probe = str(params["r_llmk_harm_probe_template"]).format(N=n_read)
    harm_probe: dict[str, Any] = {}
    # Rev 3 DRAFT option (OI-536): SENSITIVITY contrasts [arm template, selection] vs the base head12 — a harm line is
    # demonstrable where the probe OR one of them registers worse >= 1 (same D-10 exclusion); absent = Rev 2
    sens_spec = params.get("r_llmk_harm_sensitivity")
    #: printed beside the counting contrasts, NEVER counted toward `demonstrable` (R-116-12: U.ushuf12 report-only)
    sens_ro_spec = params.get("r_llmk_harm_sensitivity_report_only")

    def cell_sens(qs: list[str], spec: list[list[str]] | None) -> list[dict[str, Any]]:
        res: list[dict[str, Any]] = []
        for t, sel in spec or []:
            s_arm = str(t).format(N=n_read)
            s_kept, s_excl = control_split(s_arm, None, qs)
            sc = _contrast(rows, sels, pack, judged, (s_arm, sel), (base, "head12"),
                           population="all_judged", qids=s_kept)  # fmt: skip
            res.append({"arm": s_arm, "selection": sel, "worse": sc["worse"], "unreadable": sc["unreadable"],
                        "questions_read": len(s_kept), "excluded": s_excl,
                        "registers": bool(s_kept) and not sc["unreadable"] and sc["worse"] >= 1})  # fmt: skip
        return res

    def _with_sensitivity(entry: dict[str, Any], sens: list[dict[str, Any]]) -> dict[str, Any]:
        by = ([f"{probe}.head12"] if entry["demonstrable"] else []) + [
            f"{x['arm']}.{x['selection']}" for x in sens if x["registers"]
        ]
        return {**entry, "sensitivity": sens, "demonstrable_by": by, "demonstrable": bool(by)}

    for cell, qs_cell in (("same", same), ("cross", cross)):
        for cls in PRIORITY_CLASSES:
            qs = [q for q in qs_cell if qclass[q] == cls]
            if not qs:
                continue
            kept, excl = control_split(probe, None, qs)
            c = _contrast(rows, sels, pack, judged, (probe, "head12"), (base, "head12"),
                          population="all_judged", qids=kept)  # fmt: skip
            harm_probe[f"{cell}:{cls}"] = {"probe": probe, "worse": c["worse"], "unreadable": c["unreadable"],
                                           "questions_read": len(kept), "excluded": excl,
                                           "demonstrable": bool(kept) and not c["unreadable"] and c["worse"] > 0}  # fmt: skip
            if sens_spec is not None:
                harm_probe[f"{cell}:{cls}"] = _with_sensitivity(
                    harm_probe[f"{cell}:{cls}"], cell_sens(qs, sens_spec)
                )
            if sens_ro_spec is not None:
                harm_probe[f"{cell}:{cls}"]["sensitivity_report_only"] = cell_sens(qs, sens_ro_spec)
    secondary: dict[str, Any] = {}
    sec_t, sec_b = (
        params.get("r_llmk_secondary_arm_template"),
        params.get("r_llmk_secondary_base_arm"),
    )
    if sec_t and sec_b:
        sec_arm = str(sec_t).format(N=n_read)
        secondary = {
            "arm": sec_arm, "base": str(sec_b), "report_only": True,
            "contrast": {p: _pack_view(_contrast(rows, sels, pack, judged, (sec_arm, "head12"),
                                                 (str(sec_b), "head12"), population=p, qids=enru))
                         for p in POPULATIONS},
        }  # fmt: skip
    out: dict[str, Any] = {
        "rule": "R-LLMK",
        "live_lever": "R-114-4: keyword_mode = llm_terms is ON; this is a KEEP / REVERT reading",
        "n": n_read,
        "n_source": "r_llmk_fixed_n"
        if params.get("r_llmk_fixed_n") is not None
        else "pilot argmax",
        "pilot_argmax_n_report_only": pilot_argmax,
        "arm": arm,
        "base": base,
        "stratum": "en/ru only",
        "populations": list(pops),
        "report_only_populations": list(rep_pops),
        "class_order": list(PRIORITY_CLASSES),
        "by_class": {
            cls: {p: _pack_view(v["LLMK_vs_base"][p]) for p in pops} for cls, v in cells.items()
        },
        "report_only_by_class": {
            cls: {p: _pack_view(v["LLMK_vs_base"][p]) for p in rep_pops}
            for cls, v in rep_cells.items()
        },
        "class_chain": chains,
        # MINOR 3: None (not 0) where the population is UNREADABLE
        "pooled_net_report_only": {
            p: (None if c["unreadable"] else c["net"])
            for p in pops
            for c in [
                _contrast(
                    rows,
                    sels,
                    pack,
                    judged,
                    (arm, "head12"),
                    (base, "head12"),
                    population=p,
                    qids=enru,
                    groupings=groupings,
                )
            ]
        },  # fmt: skip
        "same": r_same,
        "cross_by_class": cross_by_class,
        "beats_known_worse": beats,
        "control_excluded_questions": control_excluded,
        # REPORT-ONLY: questions where the LIVE lever itself fell open (production falls open the same way, so the primary
        # contrast keeps them; they are excluded only from the known-worse / harm-probe contrasts)
        "lever_fall_open_ids": [q for q in enru if fell_open(by_q[q], arm)],
        # r5 NIT 1: each known-worse's read coverage beside the lever's fall-open count (the strike's denominator visible)
        "beats_coverage": {
            k: {
                "n_read": {p: v[p]["n"] for p in pops},
                "lever_fall_open_n": sum(1 for q in enru if fell_open(by_q[q], arm)),
                "enru_questions": len(enru),
            }
            for k, v in beats.items()
        },
        "harm_probe": harm_probe,
        "secondary_report_only": secondary,
    }
    # ---- revert triggers, P1 FIRST, on whatever is readable. MINOR 2: every trigger line carries its n (questions and
    # non-tied), the better / worse qids and the exact sign-flip null P(net <= observed) — a revert on ONE P1 question
    # (the owner's rule, R-114-5) reads as exactly that
    triggers: list[str] = []
    detail: list[dict[str, Any]] = []

    def trig(label: str, value: int, cs: list[Mapping[str, Any]], p: str, tail: str = "") -> None:
        k = sum(int(c["non_tied"]) for c in cs)
        better = [q for c in cs for q in c["better_ids"]]
        worse = [q for c in cs for q in c["worse_ids"]]
        null = sign_flip_null(k, -value) if value < 0 else None
        d = {"trigger": label, "population": p, "value": value, "n": sum(int(c["n"]) for c in cs),
             "non_tied": k, "better_ids": better, "worse_ids": worse, "sign_flip_null_p_net_le_observed": null}  # fmt: skip
        detail.append(d)
        triggers.append(
            f"{label} ({p}; n {d['n']}, non-tied {k}, better {better}, worse {worse}, sign-flip null "
            f"P(net <= {value}) = {null}){tail}"
        )

    p1 = cells.get("P1", {}).get("LLMK_vs_base", {})
    for p in pops:
        c = p1.get(p)
        if c is not None and not c["unreadable"] and c["net"] < 0:
            trig(f"P1 net {c['net']} < 0", int(c["net"]), [c], p)
    for p in pops:
        c = p1.get(p)
        if c is None or c["unreadable"]:
            continue
        w = _terms({p: c}, params, ("LEFT_POOL", "NEWCOMER"), (p,))["lever_class_worse"][p]
        if w > c["better"]:
            trig(f"P1 lever-class worse {w} > P1 better {c['better']}", int(c["net"]), [c], p)
    for p in pops:
        v = chains[p]["P1+P2"]
        if "P2" in cells and v is not None and v < 0:
            cs = [x["LLMK_vs_base"][p] for cls, x in cells.items() if cls in ("P1", "P2")]
            trig(f"P1+P2 net {v} < 0", int(v), cs, p, ": a P2 loss not bought by a higher class")
    out["revert_triggers"] = triggers
    out["revert_trigger_detail"] = detail
    # ---- round 3 (controller disposition condition): a REVERT resting on ONE question under family_collapsed alone — a
    # P1 or (D-8, controller) P1+P2 trigger there, NO trigger in on_pair / all_judged — stands only after the moved units'
    # alignments are D-7-LABELLED — the flag
    # names the qid and the text-free units (doc, span) to label; the reading stays REVERT-recommended, conditioned
    fam_p1 = [
        d for d in detail if d["population"] == FAMILY_COLLAPSED
    ]  # P1 net / lever-class / P1+P2
    other_p1 = [d for d in detail if d["population"] != FAMILY_COLLAPSED]
    fam_worse = sorted({q for d in fam_p1 for q in d["worse_ids"]})
    fam_fn = (groupings or {}).get(FAMILY_COLLAPSED)
    if fam_p1 and not other_p1 and len(fam_worse) == 1 and fam_fn is not None:
        q = fam_worse[0]
        out["revert_pending_alignment_labels"] = {
            "condition": (
                "the REVERT rests on a SINGLE question under family_collapsed alone (a P1 or P1+P2 trigger): it "
                "STANDS only after the moved "
                "units' alignments are D-7-labelled (a missed alignment would make this loss an artefact)"
            ),
            "qids": [q],
            "units": {
                q: _moved_units(by_q[q], sels, pack, (arm, "head12"), (base, "head12"), fam_fn)
            },
        }
    # ---- readability
    reasons: list[str] = []
    if not enru:
        reasons.append("no en/ru stratum")
    elif "P1" not in cells:
        reasons.append("no P1 question (en -> en/ru/zh/es) in the en/ru stratum (R-114-8)")
    for part in (r_same, *cross_by_class.values()):
        if part.get("reading") == "UNREADABLE":
            reasons.append(f"{part['rule']}: {part.get('unreadable_reasons')}")
    if any(v["LLMK_vs_base"][p]["unreadable"] for v in cells.values() for p in pops):
        reasons.append("a priority-class cell of the en/ru stratum is unreadable")
    for k, v in beats.items():
        if any(v[p]["unreadable"] for p in pops):
            why = (
                "its control arm is ABSENT from the capture (absence, not evidence)"
                if v[pops[0]].get("control_absent_from_capture")
                else "every question fell open / was absent (no_control_question)"
                if v[pops[0]].get("no_control_question")
                else "un-pooled or a missing arm"
            )
            reasons.append(f"a known-worse contrast is unreadable: {k}: {why}")
    if reasons:
        out["unreadable_reasons"] = reasons
    if triggers:
        out["reading"] = "REVERT-recommended"
        out["why"] = triggers
        return out
    if reasons:
        out["reading"] = "KEEP-NO-EVIDENCE"
        out["no_evidence_basis"] = [f"UNREADABLE: {r}" for r in reasons]
        return out
    lever_max = int(params["lever_class_worse_max"])
    same_terms = r_same["terms"]["LLMK_vs_base"]
    same_demo = all(v["demonstrable"] for k, v in harm_probe.items() if k.startswith("same:"))
    same_harm: bool | str = same_terms["worse_set_holds"] if same_demo else "not demonstrated"
    cross_ok: dict[str, bool | str] = {}
    for cls, part in cross_by_class.items():
        lw = part["terms"]["LLMK_vs_base"]["lever_class_worse"]
        cross_ok[cls] = (
            all(v <= lever_max for v in lw.values())
            if harm_probe.get(f"cross:{cls}", {}).get("demonstrable")
            else "not demonstrated"
        )
    struck = not all(v[p]["net"] >= 1 for v in beats.values() for p in pops)
    out["same_harm_ok"] = same_harm
    out["cross_harm_ok"] = cross_ok
    out["struck_by_known_worse"] = struck
    basis: list[str] = []
    no_worse = f"the harm probe {probe} registers no worse" + (
        " nor does any sensitivity contrast "
        + str([f"{str(t).format(N=n_read)}.{sel}" for t, sel in sens_spec])
        if sens_spec is not None
        else ""
    )
    if not same_terms["direction"]:
        nets = {p: v["net"] for p, v in r_same["contrasts"]["LLMK_vs_base"].items()}
        basis.append(f"same-cell direction fails (net by population {nets})")
    if same_harm is False:
        basis.append(
            f"same-cell worse-set fails: lever-class worse {same_terms['lever_class_worse']}"
        )
    elif same_harm == "not demonstrated":
        basis.append(f"same-cell harm not demonstrated ({no_worse})")
    for cls, v in cross_ok.items():
        if v is False:
            basis.append(f"cross {cls} harm over its cap {lever_max}")
        elif v == "not demonstrated":
            basis.append(f"cross {cls} harm not demonstrated ({no_worse})")
    if struck:
        basis.append(
            f"STRUCK / non-discriminating: {arm} does not beat every known-worse by net >= 1"
        )
    basis.extend(_chain_failures({"LLMK_vs_base": chains}))
    out["no_evidence_basis"] = basis
    out["reading"] = "KEEP-NO-EVIDENCE" if basis else "KEEP-with-evidence"
    return out


def fall_open_kind(arm: str) -> str:
    """The fall-open flag's ``<kind>`` of an arm name: the part before ``@`` (a ``U:`` prefix dropped), lowercased —
    LLMKX@5 -> llmkx, KWRandX@5 -> kwrandx, LLMK@5 -> llmk, KWRand@5 -> kwrand, KFLAT@5 -> kflat (rp_arms_kw / rp_arms_en
    write ``keyword_llm_fallback:<kind>:<failure>``)."""
    return arm.split(":")[-1].split("@")[0].lower()


def fell_open(row: Mapping[str, Any], arm: str) -> bool:
    """True when the capture RECORDED that ``arm``'s keyword list fell open on this question (the row's ``flags``)."""
    prefix = f"keyword_llm_fallback:{fall_open_kind(arm)}:"
    return any(str(f).startswith(prefix) for f in row.get("flags") or [])


def _moved_units(
    row: Mapping[str, Any],
    sels: Any,
    pack: Mapping[str, Any],
    a: tuple[str, str],
    b: tuple[str, str],
    group_fn: GroupFn,
) -> dict[str, list[dict[str, Any]]]:
    """Text-free (doc, span) of one question's MOVED units under a grouping: ``lost`` = the units of every group the
    baseline ``b`` hits and the arm ``a`` misses; ``arm_only`` = the relevant units the arm hits that the baseline's
    selection does not (the candidates for a missed alignment of a lost unit)."""
    q = str(row["qid"])
    ch = row["chunks"]
    sa, sb = sels[q][a[0]][a[1]], sels[q][b[0]][b[1]]
    units = relevant_units(pack[q], population="all_judged") if q in pack else []

    def ref(u: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "doc": str(u.get("doc")),
            "char_start": int(u["char_start"]),
            "char_end": int(u["char_end"]),
        }

    lost = [
        ref(u)
        for g in group_fn(units)
        if any(_hit(sb, x, ch) for x in g) and not any(_hit(sa, x, ch) for x in g)
        for u in g
    ]
    arm_only = [ref(u) for u in units if _hit(sa, u, ch) and not _hit(sb, u, ch)]
    return {"lost": lost, "arm_only": arm_only}


def _production_row(
    rows: list[Mapping[str, Any]],
    sels: Any,
    pack: Mapping[str, Any],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    *,
    enru: list[str],
    qclass: Mapping[str, str],
    n: int | None,
) -> dict[str, Any]:
    """Rev 3 DRAFT (lanes/pf PLAN row 4, session 115): the PRODUCTION-SHAPED R-POOL contrast — the union pool WITH the shipped
    keyword leg vs the pre-flip pool with the same leg (U:LLMKX@N vs LLMKX@N at N = r_llmk_fixed_n) — on the en/ru stratum,
    by priority class, with its ushuf12 known-worse. REPORT-ONLY: it never enters R-POOL's reading / why / terms, and reads
    on_pair / all_judged only (no alignment population, so it is invariant across the two maps)."""
    if n is None:
        return {
            "report_only": True,
            "reading_note": "no N (neither r_llmk_fixed_n nor a pilot selection)",
        }
    arm = str(params[PRODUCTION_KEYS[0]]).format(N=n)
    base = str(params[PRODUCTION_KEYS[1]]).format(N=n)
    contrasts = {
        "PROD_vs_base": ((arm, "head12"), (base, "head12")),
        "KW_prod_ushuf12_vs_base": ((arm, "ushuf12"), (base, "head12")),
    }
    cells = _class_cells(rows, sels, pack, judged, contrasts, enru, qclass, POPULATIONS, None)
    return {
        "report_only": True,
        "note": "REPORT-ONLY production-shaped row (PREREG Rev 3 draft R3.4): never a gate on the R-POOL flip",
        "arm": arm,
        "base": base,
        "n": n,
        "stratum": "en/ru only",
        "questions": len(enru),
        "contrasts": {
            c: {
                p: _pack_view(_contrast(rows, sels, pack, judged, a, b, population=p, qids=enru))
                for p in POPULATIONS
            }
            for c, (a, b) in contrasts.items()
        },
        "by_class": {
            cls: {c: {p: _pack_view(v[c][p]) for p in POPULATIONS} for c in v}
            for cls, v in cells.items()
        },
    }


#: the fields ``_rule`` derives from the labels AFTER its readability gate; an override to UNREADABLE moves them
_DECIDED_FIELDS = ("reading", "why", "known_worse_fails_the_rule")


def _override_unreadable(rule_out: dict[str, Any], reason: str) -> None:
    """Turn a decided rule row into NO READING without leaving a decided-looking basis beside it (Fable r3 code MINOR-1): the
    label-derived verdict fields move under ``before_override`` (kept for the record, never read as the verdict)."""
    if rule_out.get("reading") != "UNREADABLE":
        rule_out.setdefault("before_override", {}).update(
            {k: rule_out.pop(k) for k in _DECIDED_FIELDS if k in rule_out}
        )
    rule_out["reading"] = "UNREADABLE"
    rule_out.setdefault("unreadable_reasons", []).append(reason)


def _seeded_check(
    rows: list[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    *,
    llmk_n: int | None,
    sel_arm: str,
    groupings: Any,
    strata: list[str] | None,
) -> dict[str, Any]:
    """R-132-12 (2): read R-COUNT on the SEEDED copy (``oi341x_seed.seed_known_good``) and PASS iff the copy is readable and
    every PRIMARY contrast holds (direction + worse-set) — "use more" through R-COUNT's own parts. The copy's known-worse is
    printed beside it, report-only (the seeded world leaves the wire order, and so fusedN, as it was). Under
    ``SEEDED_UNJUDGED_KEY`` "miss" (lane SEEDFIX) an unjudged refill reads as a judged non-relevant chunk, the comparator-side
    lean of that rule is bounded in ``refill.comparator_bound``, and the seeded KNOWN-BAD (``oi341x_seed.seed_known_bad``) is
    printed REPORT-ONLY beside the verdict (never moves it); absent the key, the Rev 3 path runs unchanged."""
    from oi341x_seed import seed_known_bad, seed_known_good

    graded = apply_second_grade(pack, params)
    seeded_rows, record = seed_known_good(
        rows,
        graded,
        strata=strata,
        keep_top=KEEP_TOP,
        is_movable=is_movable,
    )
    sub_params = {
        k: v
        for k, v in params.items()
        if k not in ("r_count_seeded_known_good", "r_count_kw_must_fail", SEEDED_UNJUDGED_KEY)
    }
    policy = params.get(SEEDED_UNJUDGED_KEY)
    if policy is None:  # Rev 3 as pinned: byte-identical to the session-132 reader
        sub = read_rules(
            seeded_rows,
            pack,
            judged,
            sub_params,
            llmk_n=llmk_n,
            sel_arm=sel_arm,
            groupings=groupings,
        )["R-COUNT"]
        return {
            "verdict": "PASS" if _seeded_holds(sub) else "FAIL",
            "record": record,
            "seeded_reading": sub.get("reading"),
            "seeded_known_worse_fails_the_rule_report_only": sub.get("known_worse_fails_the_rule"),
        }

    def read_world(world: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        w_rows, w_judged, refill = _apply_unjudged_policy(rows, world, judged, str(policy))
        sub = read_rules(
            w_rows, pack, w_judged, sub_params, llmk_n=llmk_n, sel_arm=sel_arm, groupings=groupings
        )["R-COUNT"]
        return sub, refill

    sub, refill = read_world(seeded_rows)
    refill["comparator_bound"] = _comparator_bound(sub, rows, seeded_rows, judged)
    bad_rows, bad_record = seed_known_bad(
        rows, graded, strata=strata, is_movable=is_movable, landing=_known_bad_landing
    )
    bad, bad_refill = read_world(bad_rows)
    bad_seeded = {
        str(r0["qid"]) for r0, r1 in zip(rows, bad_rows, strict=True) if r0["arms"] != r1["arms"]
    }
    good_holds = _seeded_holds(sub)
    return {
        # the verdict is the KNOWN-GOOD alone (R-132-12 (2)): a plumbing check of the reader's parts — its PASS is never
        # evidence about the lever (Fable rcount-reading r1 section 3). The known-bad below is REPORT-ONLY (Fable seedfix r1
        # MAJOR-2: with every relevant chunk past the landing its primary nets among the seeded questions are 0 by
        # construction, so it cannot fail)
        "verdict": "PASS" if good_holds else "FAIL",
        "record": record,
        "unjudged_policy": policy,
        "refill": refill,
        "known_good_holds": good_holds,
        "seeded_reading": sub.get("reading"),
        "seeded_known_worse_fails_the_rule_report_only": sub.get("known_worse_fails_the_rule"),
        "seeded_known_bad": {
            "report_only": True,
            "holds": _seeded_holds(bad),
            "record": bad_record,
            "refill": bad_refill,
            "seeded_reading": bad.get("reading"),
            # counts only: the known-bad's primary better / worse per population, overall and among the SEEDED questions
            # (the governed movable ones the seed moved). Among the seeded ones both are 0 by construction once every
            # relevant chunk sits past the landing; the record shows it, so a leak would be visible (Fable seedfix r1 E6).
            # The overall count also carries the UNSEEDED questions' real differences (e.g. a non-movable question whose U
            # holds more passages >= tau than T10).
            "primary_counts": {
                c: {
                    pop: {
                        "better": v.get("better"),
                        "worse": v.get("worse"),
                        "better_in_seeded": len(set(v.get("better_ids", [])) & bad_seeded),
                        "worse_in_seeded": len(set(v.get("worse_ids", [])) & bad_seeded),
                    }
                    for pop, v in bad.get("contrasts", {}).get(c, {}).items()
                    if isinstance(v, Mapping)
                }
                for c in ("UheadN_vs_U12", "UheadN_vs_T10")
            },
        },
    }


def _seeded_holds(sub: Mapping[str, Any]) -> bool:
    """The R-132-12 (2) pass rule on a seeded sub-read: readable and every PRIMARY contrast's direction + worse-set holds."""
    primary = ("UheadN_vs_U12", "UheadN_vs_T10")
    return sub.get("reading") != "UNREADABLE" and all(
        sub["terms"][c]["direction"] and sub["terms"][c]["worse_set_holds"] for c in primary
    )


def _known_bad_landing(arm_record: Mapping[str, Any]) -> int:
    """The known-bad seed's landing slot per arm: past the arm's headN (N = min(>= tau count, CEILING)), never above 12."""
    tau = float(arm_record["tau"])
    eligible = sum(1 for _c, s in arm_record["reranked"] if float(s) >= tau)
    return max(KEEP_TOP, min(eligible, CEILING))


#: R-COUNT's primary contrasts -> their COMPARATOR selection (the side where reading a refill as a miss leans toward PASS)
_COMPARATORS = {"UheadN_vs_U12": ("U", "head12"), "UheadN_vs_T10": ("T10", "head12")}


def seeded_refills_by_selection(
    real_rows: list[Mapping[str, Any]],
    seeded_rows: list[Mapping[str, Any]],
    judged: set[tuple[str, str]],
) -> dict[str, dict[str, set[str]]]:
    """qid -> "<arm>.<selection>" -> the UNJUDGED REFILL chunks of that seeded selection: chunks of an R-COUNT selection
    (``SEEDED_SELECTIONS``) in the seeded row that the SAME real selection did not hold and no labelling round pooled for that
    question. Label-free (pool membership only). The ``c not in was`` test is a belt: on the real path a pool that misses a
    REAL selected chunk already reads UNREADABLE, so on a readable round only refills can be unjudged."""
    real = _sels(list(real_rows))
    seeded = _sels(list(seeded_rows))
    out: dict[str, dict[str, set[str]]] = {}
    for q, arms in seeded.items():
        for arm, sel in SEEDED_SELECTIONS:
            if arm not in arms:
                continue
            was = set(real[q][arm][sel])
            new = {c for c in arms[arm][sel] if c not in was and (q, c) not in judged}
            if new:
                out.setdefault(q, {})[f"{arm}.{sel}"] = new
    return out


def seeded_refills(
    real_rows: list[Mapping[str, Any]],
    seeded_rows: list[Mapping[str, Any]],
    judged: set[tuple[str, str]],
) -> dict[str, set[str]]:
    """qid -> every unjudged refill chunk of the seeded copy (``seeded_refills_by_selection`` flattened per question)."""
    return {
        q: set().union(*by_sel.values())
        for q, by_sel in seeded_refills_by_selection(real_rows, seeded_rows, judged).items()
    }


def _comparator_bound(
    sub: Mapping[str, Any],
    real_rows: list[Mapping[str, Any]],
    seeded_rows: list[Mapping[str, Any]],
    judged: set[tuple[str, str]],
) -> dict[str, Any]:
    """Fable seedfix r1 MINOR-2 — "miss" is conservative on the LEVER side (U.headN) but leans toward PASS on the COMPARATOR
    side: a really-relevant refill in U.head12 / T10.head12 would have made the comparator hit. Per primary contrast and
    population: the refill pairs per comparator selection, the questions whose comparator selection holds one, and two
    worst-case nets — ``net_if_equal`` (each such "better" were "equal") and ``net_if_worse`` (each such question, "better" or
    "equal", were "worse": a multi-chunk refill can turn a question round). ``net_if_worse`` counts every exposed non-worse
    question, in the contrast's population or not, so it is a LOWER bound on the net (conservative). REPORT-ONLY; read beside
    the floors — the record carries the bound, so a later round need not re-run lane SEEDFIX's side probe p02."""
    by_sel = seeded_refills_by_selection(real_rows, seeded_rows, judged)
    per_sel: dict[str, int] = {}
    for sels in by_sel.values():
        for k, v in sels.items():
            per_sel[k] = per_sel.get(k, 0) + len(v)
    out: dict[str, Any] = {"refill_pairs_by_selection": dict(sorted(per_sel.items()))}
    for c, (arm, sel) in _COMPARATORS.items():
        exposed = {q for q, sels in by_sel.items() if f"{arm}.{sel}" in sels}
        cell: dict[str, Any] = {
            "comparator": f"{arm}.{sel}",
            "questions_with_comparator_refill": len(exposed),
        }
        for pop in POPULATIONS:
            con = sub.get("contrasts", {}).get(c, {}).get(pop)
            if not con:
                continue
            b = sum(1 for q in con.get("better_ids", []) if q in exposed)
            w_ids = set(con.get("worse_ids", []))
            n_exposed_non_worse = sum(1 for q in exposed if q not in w_ids)
            cell[pop] = {
                "better": con.get("better"),
                "worse": con.get("worse"),
                "better_with_comparator_refill": b,
                "net_if_equal": int(con.get("better", 0)) - b - int(con.get("worse", 0)),
                "net_if_worse": int(con.get("better", 0))
                - b
                - int(con.get("worse", 0))
                - n_exposed_non_worse,
            }
        out[c] = cell
    return out


def _apply_unjudged_policy(
    real_rows: list[Mapping[str, Any]],
    seeded_rows: list[dict[str, Any]],
    judged: set[tuple[str, str]],
    policy: str,
) -> tuple[list[dict[str, Any]], set[tuple[str, str]], dict[str, Any]]:
    """``SEEDED_UNJUDGED_KEY`` "miss": every unjudged refill joins the judged set (a judged chunk that overlaps no relevant unit
    reads as a miss — exactly a NON-relevant grade). Returns the rows, the judged set the sub-read uses and a counts-only
    record. Any other policy refuses (``_check_rev3`` refuses it first)."""
    if policy not in SEEDED_UNJUDGED_POLICIES:
        raise FlipRefused(
            f"{SEEDED_UNJUDGED_KEY} {policy!r} must be one of {SEEDED_UNJUDGED_POLICIES}"
        )
    refills = seeded_refills(real_rows, seeded_rows, judged)
    rec: dict[str, Any] = {
        "unjudged_refill_questions": len(refills),
        "unjudged_refill_pairs": sum(len(v) for v in refills.values()),
    }
    return seeded_rows, judged | {(q, c) for q, cs in refills.items() for c in cs}, rec


def read_rules(
    rows: list[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    *,
    llmk_n: int | None,
    sel_arm: str = "U",
    groupings: Mapping[str, GroupFn] | None = None,
) -> dict[str, Any]:
    """Every rule. ``llmk_n`` = the PILOT argmax (select_llmk_n); a PREREG ``r_llmk_fixed_n`` GOVERNS R-LLMK's N and the
    argmax is then report-only (fold F3). ``groupings`` = population -> GroupFn: ``family_collapsed`` = the per-passage
    ALIGNMENT grouping (``--alignment-map``) and ``family_document_bound`` = the document-level family grouping
    (``--family-map``, REPORT-ONLY everywhere). The alignment population is
    REQUIRED for R-LLMK unless the PREREG says ``r_llmk_family_collapsed: "report-only"``; report-only for R-POOL /
    R-COUNT. Refuses a row whose pair has no priority class."""
    pack_in, rows_in = (
        pack,
        list(rows),
    )  # the inputs as given (the seeded check re-reads a copy of them)
    pack = apply_second_grade(pack, params)  # R3.9 A1 (absent key: unchanged)
    capture_rows = list(
        rows
    )  # the LABEL-FREE capture, before A2 — what pincheck sees (r_count_n_movable_min)
    rows, unanchored = drop_unanchored(rows, pack, params)  # R3.9 A2 (absent key: unchanged)
    qclass = _row_classes(params, rows)
    sels = _sels(rows)
    by_q = {str(r["qid"]): r for r in rows}
    allq = sorted(by_q)
    out: dict[str, Any] = {}
    fam = dict(report_populations=GROUPED_POPULATIONS, groupings=groupings)
    out["R-POOL"] = _rule(
        "R-POOL", rows, sels, pack, judged, params,
        contrasts={"U12_vs_T10": (("U", "head12"), ("T10", "head12"))},
        primary=("U12_vs_T10",),
        known_worse={"KW_Ushuf12_vs_T10": (("U", "ushuf12"), ("T10", "head12")),
                     "KW_d25_vs_T10": (("d25", "head12"), ("T10", "head12"))},
        lever_classes=("LEFT_POOL",), qids=allq, enru_required=True, qclass=qclass, **fam,
    )  # fmt: skip
    enru = [q for q in allq if _is_enru(by_q[q])]
    fixed = params.get("r_llmk_fixed_n")
    n_read = int(fixed) if fixed is not None else llmk_n
    if (
        params.get(PRODUCTION_KEYS[0]) is not None
    ):  # Rev 3 DRAFT: report-only, never moves R-POOL's reading
        out["R-POOL"]["production_row_report_only"] = _production_row(
            rows, sels, pack, judged, params, enru=enru, qclass=qclass, n=n_read
        )
    active = [q for q in allq if sel_arm in by_q[q]["arms"] and is_active(by_q[q]["arms"][sel_arm])]
    sel = _rule(
        "R-SEL", rows, sels, pack, judged, params,
        contrasts={"UDF_vs_UheadN": ((sel_arm, "docfirst38"), (sel_arm, "headN"))},
        primary=("UDF_vs_UheadN",),
        report_only={"UDF_vs_U12": ((sel_arm, "docfirst38"), (sel_arm, "head12"))},
        known_worse={"KW_UrandN_vs_UheadN": ((sel_arm, "randN"), (sel_arm, "headN"))},
        lever_classes=("DOC_ORDER",), qids=active, enru_required=True, qclass=qclass,
    )  # fmt: skip
    sel["report_only"] = (
        "R-114-1: document_first is NOT read for a flip in session 114 (deferred to the Wave 10 opening) — "
        "this reading is REPORT-ONLY"
    )
    sel["sel_arm"] = sel_arm
    sel["n_active"] = len(active)
    sel["active_ids"] = active
    if len(active) < int(params["r_sel_n_active_min"]):
        sel["reading"] = "UNREADABLE"
        sel.setdefault("unreadable_reasons", []).append(
            f"n_active {len(active)} < r_sel_n_active_min {params['r_sel_n_active_min']} (the lever acts only where "
            "the >= tau count exceeds the ceiling)"
        )
    out["R-SEL"] = sel
    count_strata = params.get(
        "r_count_strata"
    )  # Rev 3 DRAFT (OI-534); absent = every stratum (Rev 2)
    count_q = (
        allq
        if count_strata is None
        else [q for q in allq if by_q[q].get("stratum") in count_strata]
    )
    count_params, count_floors = _count_floor_params(params, rows, count_q)  # R3.9 A3
    out["R-COUNT"] = _rule(
        "R-COUNT", rows, sels, pack, judged, count_params,
        contrasts={"UheadN_vs_U12": (("U", "headN"), ("U", "head12")),
                   "UheadN_vs_T10": (("U", "headN"), ("T10", "head12"))},
        primary=("UheadN_vs_U12", "UheadN_vs_T10"),
        known_worse={"KW_UfusedN_vs_U12": (("U", "fusedN"), ("U", "head12"))},
        lever_classes=("DISPLACED",), qids=count_q, enru_required=True, qclass=qclass, **fam,
    )  # fmt: skip
    if count_floors is not None:
        out["R-COUNT"]["floors"] = count_floors
        need = count_floors.get("n_movable_min")
        if need is not None:
            # R3.9: the minimum is read on the LABEL-FREE capture (before A2), the same count pincheck compares before the
            # tag — never on the label-dependent post-A2 set (A3's floors use that one)
            n_cap = n_movable_capture(capture_rows, count_strata)
            count_floors["n_movable_capture"] = n_cap
            if n_cap < need:  # under-powered round -> NO READING
                _override_unreadable(
                    out["R-COUNT"],
                    f"n_movable_capture {n_cap} < r_count_n_movable_min {need} (the round cannot show the count "
                    "lever's effect at the registered power)",
                )
    rc = out["R-COUNT"]
    if params.get("r_count_kw_must_fail") and rc.get("known_worse_fails_the_rule") is False:
        _override_unreadable(
            rc,
            "R-132-12 (1): R-COUNT's built-in known-worse (KW_UfusedN_vs_U12, passages without the reranker) does not "
            "fail the rule — the instrument does not discriminate on this round",
        )
    if params.get("r_count_seeded_known_good") and rc.get("reading") == "UNREADABLE":
        # already NO READING (the minimum, check (1) or an unreadable contrast): the seeded read cannot change it (Fable r4 NIT-2)
        rc["seeded_known_good"] = {"verdict": "SKIPPED", "why": "the reading is already UNREADABLE"}
    elif params.get("r_count_seeded_known_good"):
        rc["seeded_known_good"] = _seeded_check(
            rows_in, pack_in, judged, params, llmk_n=llmk_n, sel_arm=sel_arm, groupings=groupings,
            strata=None if count_strata is None else list(count_strata),
        )  # fmt: skip
        if rc["seeded_known_good"]["verdict"] != "PASS":
            _override_unreadable(
                rc,
                "R-132-12 (2): the SEEDED known-good (real relevant passages moved from inside the top 12 to just past "
                "them) does not read use-more through R-COUNT's own parts",
            )
    if count_strata is not None:
        out["R-COUNT"]["governed_strata"] = list(count_strata)
        excluded: dict[str, int] = {}
        for q in allq:
            if q not in set(count_q):
                st = str(by_q[q].get("stratum"))
                excluded[st] = excluded.get(st, 0) + 1
        out["R-COUNT"]["excluded_strata_report_only"] = dict(sorted(excluded.items()))
    if n_read is None:
        out["R-LLMK"] = {
            "rule": "R-LLMK",
            "reading": "KEEP-NO-EVIDENCE",
            "revert_triggers": [],
            "unreadable_reasons": ["no N: neither r_llmk_fixed_n nor a pilot selection"],
            "no_evidence_basis": ["UNREADABLE: no N"],
        }
    else:
        out["R-LLMK"] = _llmk_reading(
            rows, sels, pack, judged, params, enru=enru, qclass=qclass, n_read=n_read,
            pilot_argmax=llmk_n, groupings=groupings,
        )  # fmt: skip
    if unanchored is not None:
        for v in out.values():
            v["unanchored_excluded"] = unanchored
    loaded = {str(r.get("stratum")) for r in rows_in}
    # lane RCF (Fable RCB r1 MINOR-3): on a W9-F reading the reader stamps what pincheck does not gate
    if loaded and loaded <= set(W9F_STRATA):
        for r in W9F_REPORT_ONLY_RULES:
            out[r]["report_only_r132_8"] = W9F_SCOPE
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _jl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").split("\n") if x.strip()]


def load_capture(paths: list[Path]) -> list[dict[str, Any]]:
    """Merge captures by qid (arms, chunks and ``flags`` unioned; the s112 T10 arm lives in its own capture file)."""
    rows: dict[str, dict[str, Any]] = {}
    for p in paths:
        for r in _jl(p):
            q = str(r["qid"])
            if q not in rows:
                rows[q] = {**r, "arms": dict(r["arms"]), "chunks": dict(r["chunks"]),
                           "flags": list(r.get("flags") or [])}  # fmt: skip
            else:
                rows[q]["arms"].update(r["arms"])
                rows[q]["chunks"].update(r["chunks"])
                # the fall-open flags of EVERY capture file (D-10 reads them; the arms of a later file carry its flags)
                seen = rows[q]["flags"]
                seen.extend(f for f in (r.get("flags") or []) if f not in seen)
    return [rows[q] for q in sorted(rows)]


def _stratum(capture: list[Path], pack: Path, pool: Path, need_groups: Path, tag: str):
    rows = load_capture(capture)
    for r in rows:
        r["stratum"] = tag
    return (
        rows,
        {r["id"]: r for r in _jl(pack)},
        judged_pairs(_jl(pool), json.loads(need_groups.read_text())),
    )


def add_w9f_stratum_args(ap: argparse.ArgumentParser, *, with_pack: bool) -> None:
    """``--<tag>-capture/-pool/-need-groups`` (+ ``-pack`` for the reader) for each W9-F stratum (session 133, PLAN-W9F43
    S1 (a)); pincheck passes ``with_pack=False`` (it is label-free: no pack argument may exist)."""
    for tag in W9F_STRATA:
        ap.add_argument(f"--{tag}-capture", type=Path, nargs="+", help=f"the {tag} captures")
        ap.add_argument(f"--{tag}-pool", type=Path, help=f"the {tag} judged pool (membership)")
        ap.add_argument(f"--{tag}-need-groups", type=Path)
        if with_pack:
            ap.add_argument(f"--{tag}-pack", type=Path, help=f"the {tag} folded pack")


def w9f_stratum_inputs(
    args: argparse.Namespace, *, with_pack: bool
) -> list[tuple[str, list[Path], Path, Path, Path | None]]:
    """(tag, captures, pool, need_groups, pack-or-None) per W9-F stratum given; a partial set REFUSES by name."""
    out: list[tuple[str, list[Path], Path, Path, Path | None]] = []
    for tag in W9F_STRATA:
        key = tag.replace("-", "_")
        cap = getattr(args, f"{key}_capture")
        pool = getattr(args, f"{key}_pool")
        ng = getattr(args, f"{key}_need_groups")
        pk = getattr(args, f"{key}_pack") if with_pack else None
        given = [x is not None for x in (cap, pool, ng, *((pk,) if with_pack else ()))]
        if not any(given):
            continue
        if not all(given):
            need = f"--{tag}-capture --{tag}-pool --{tag}-need-groups" + (
                f" --{tag}-pack" if with_pack else ""
            )
            raise FlipRefused(f"the {tag} stratum needs all of {need}")
        out.append((tag, list(cap), pool, ng, pk))
    return out


def check_w9f_pairs(rows: list[Mapping[str, Any]], tag: str) -> None:
    """A W9-F stratum is an EN/RU stratum (``_is_enru``): every row must carry an en/ru pair, so the en/ru cell can never
    absorb a question of another pair (a visual or zh/es row refuses here, by count)."""
    bad = sorted({str(r.get("pair")) for r in rows if r.get("pair") not in ENRU_PAIRS})
    if bad:
        n = sum(1 for r in rows if r.get("pair") not in ENRU_PAIRS)
        raise FlipRefused(
            f"the {tag} stratum holds {n} row(s) whose pair is not en/ru ({bad}); a W9-F stratum carries "
            f"{list(ENRU_PAIRS)} only"
        )


#: owner ruling R-132-8 (PREREG-oi341x card C0 scope, R3.2): at the W9-F re-read only R-COUNT decides; R-POOL / R-LLMK /
#: R-SEL print REPORT-ONLY (the 2-arm W9-F capture carries no d25 / LLMKX arm). Every other reading: R3.2's three gated
#: rules (R-SEL report-only, R-114-1). Shared by pincheck's gate and the reader's stamp (lane RCF, Fable RCB r1 MINOR-3).
R32_GATED_RULES = ("R-POOL", "R-COUNT", "R-LLMK")
W9F_GATED_RULES = ("R-COUNT",)
W9F_REPORT_ONLY_RULES = ("R-POOL", "R-LLMK", "R-SEL")
W9F_SCOPE = "R-132-8: at the W9-F re-read only R-COUNT decides; R-POOL / R-LLMK / R-SEL are printed, never gated"
R32_SCOPE = "R3.2: R-POOL, R-COUNT, R-LLMK gated; R-SEL report-only (R-114-1)"


def gated_rules(strata: set[str]) -> tuple[tuple[str, ...], str]:
    """Which rules decide, by the LOADED strata: a W9-F load (W9-F strata only — ``check_loaded_strata`` refuses a mix)
    gates R-COUNT alone (R-132-8); every other load keeps R3.2's three."""
    if strata & set(W9F_STRATA):
        return W9F_GATED_RULES, W9F_SCOPE
    return R32_GATED_RULES, R32_SCOPE


def check_loaded_strata(loaded: set[str], params: Mapping[str, Any]) -> None:
    """Lane RCF (session 133; Fable review of RCB r1 MINOR-1 / MINOR-2), called by the reader's and pincheck's CLIs after
    every stratum is loaded (``loaded`` = the strata that hold >= 1 question):

    * MINOR-2 — a MIXED load (a W9-F stratum beside the pilot or the session-114 en/ru stratum) REFUSES: no defined reading
      mixes them (PLAN-W9F43 section 1: the pilot is not re-pooled; the s114 en/ru inputs are lost), and R-132-8's gated set
      is keyed on the loaded strata, so a mix would silently drop R-POOL / R-LLMK from a Rev 2-shaped gate;
    * MINOR-1 — every stratum ``r_count_strata`` names must be LOADED, or R-COUNT's governed stratum (its reachability, its
      movable count) goes unchecked while the minimum is cleared on the others. Absent key (Rev 2): nothing to check."""
    w9f = loaded & set(W9F_STRATA)
    other = loaded - set(W9F_STRATA)
    if w9f and other:
        raise FlipRefused(
            f"a MIXED load: the W9-F strata {sorted(w9f)} beside {sorted(other)} — a W9-F reading loads the W9-F strata "
            "ONLY (PLAN-W9F43 section 1; R-132-8 scopes the gate by the loaded strata)"
        )
    governed = params.get("r_count_strata")
    if governed is not None:
        missing = [t for t in governed if t not in loaded]
        if missing:
            raise FlipRefused(
                f"r_count_strata stratum(s) {missing} not loaded (loaded: {sorted(loaded)}) — every governed "
                "stratum must be given (--<tag>-capture / -pool / -need-groups), or R-COUNT's reachability and movable "
                "count would be read on part of it"
            )


def _grouping_census(
    pack: Mapping[str, Mapping[str, Any]],
    fn: GroupFn,
    key_of: Callable[[Mapping[str, Any]], str | None],
    doc_of: Callable[[Mapping[str, Any]], str],
) -> dict[str, int]:
    """Text-free, over every pack question's all_judged relevant units: units; groups made; merged_groups (>= 2 units —
    the only place the population can differ from all_judged); unmapped_units (the map names no group); and
    keyed_buckets_with_two_units_of_one_document (a key shared by two units of one document: MERGED by the alignment
    grouping — a chunk-split or duplicate-judgment passage — and DISSOLVED by the document-bound grouping, D-7)."""
    units = groups = merged = unmapped = same_doc = 0
    for item in pack.values():
        us = relevant_units(item, population="all_judged")
        gs = fn(us)
        units += len(us)
        groups += len(gs)
        merged += sum(1 for g in gs if len(g) > 1)
        buckets: dict[str, list[str]] = {}
        for u in us:
            k = key_of(u)
            if k is None:
                unmapped += 1
            else:
                buckets.setdefault(k, []).append(doc_of(u))
        same_doc += sum(1 for d in buckets.values() if len(set(d)) < len(d))
    return {
        "units": units,
        "groups": groups,
        "merged_groups": merged,
        "unmapped_units": unmapped,
        "keyed_buckets_with_two_units_of_one_document": same_doc,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--prereg", type=Path, required=True)
    ap.add_argument(
        "--pilot-capture",
        type=Path,
        nargs="+",
        help=(
            "the s112 pilot captures (tau 0.10): R-POOL / R-SEL / R-COUNT's pilot rows. Optional since session 133: a W9-F "
            "reading carries no pilot (PLAN-W9F43 section 1: the pilot is not re-pooled); at least one stratum is required"
        ),
    )
    ap.add_argument(
        "--pilot-llmk-capture",
        type=Path,
        nargs="*",
        default=[],
        help=(
            "L-KW's PILOT capture of its LLMK / known-worse arms, which RE-CARRIES T10 at the shipped tau (0.50): "
            "merged LAST over the pilot captures for R-LLMK's N selection ONLY (merging it into the other rules' rows "
            "would put a 0.50 T10 against a 0.10 U — a cross-tau contrast the reader refuses)"
        ),
    )
    ap.add_argument(
        "--pilot-pack",
        type=Path,
        help="the pilot pack (after L-KW's top-up: the merged one)",
    )
    ap.add_argument(
        "--pilot-pool",
        type=Path,
        help="the pilot judged pool (after L-KW's top-up: the merged one)",
    )
    ap.add_argument("--pilot-need-groups", type=Path)
    ap.add_argument("--enru-capture", type=Path, nargs="+")
    ap.add_argument("--enru-pack", type=Path)
    ap.add_argument("--enru-pool", type=Path)
    ap.add_argument("--enru-need-groups", type=Path)
    add_w9f_stratum_args(ap, with_pack=True)
    ap.add_argument(
        "--sel-arm", default="U", help="R-SEL's arm (L-DQ's selected depth arm, stated)"
    )
    ap.add_argument(
        "--alignment-map",
        type=Path,
        help=(
            "lane L-TX's TEXT-FREE PER-PASSAGE alignment map (JSONL {doc_sha256, char_start, char_end, group}): the "
            "family_collapsed population (REQUIRED for R-LLMK unless the PREREG says report-only — a required reading "
            "without it refuses; report-only for R-POOL / R-COUNT)"
        ),
    )
    ap.add_argument(
        "--family-map",
        type=Path,
        help=(
            "lane L-TX's TEXT-FREE DOCUMENT-level translation-family map (doc sha256 -> family id): the "
            "family_document_bound population, REPORT-ONLY everywhere (it cannot tell distinct passages apart)"
        ),
    )
    ap.add_argument(
        "--manifest",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "eval" / "real" / "corpus" / "manifest.json",
        help="the promoted manifest: resolves the pack's document paths to sha256 for the two maps",
    )
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        params = parse_params(
            args.prereg.read_text(encoding="utf-8"),
            alignment_map_given=args.alignment_map is not None,
        )
        absent = [k for k in AMENDMENT_PARAMS if k not in params]
        if absent:
            raise FlipRefused(
                f"flip-rule-params lacks {absent} — the session-114 amendment (R-114-4/5/6; SESSION-PLAN §5 F2/F3) "
                "must be in the PREREG before any reading"
            )
        groupings: dict[str, GroupFn] = {}
        fam_rec: dict[str, Any] | None = None
        aln_rec: dict[str, Any] | None = None
        shas = load_manifest_shas(args.manifest) if (args.family_map or args.alignment_map) else {}
        census_keys: dict[str, Callable[[Mapping[str, Any]], str | None]] = {}
        if args.alignment_map:
            aln_rows, aln_rec = load_alignment_map(args.alignment_map)
            groupings[FAMILY_COLLAPSED] = alignment_group_fn(aln_rows, shas)
            census_keys[FAMILY_COLLAPSED] = lambda u: alignment_key(u, aln_rows, shas)
        if args.family_map:
            fmap, fam_rec = load_family_map(args.family_map, args.manifest)
            groupings[FAMILY_DOCUMENT_BOUND] = family_document_bound_fn(fmap, shas)
            census_keys[FAMILY_DOCUMENT_BOUND] = lambda u: (
                fmap.get(str(u.get("doc"))) or fmap.get(_unit_doc(u, shas))
            )
        pin: dict[str, Any] = {"verified": False}
        w9f = w9f_stratum_inputs(args, with_pack=True)
        if not (args.pilot_capture or args.enru_capture or w9f):
            raise FlipRefused(
                "no stratum given: pass the --pilot-* inputs, --enru-*, or a W9-F stratum (--w9f-enru-* / --w9f-oi341-*)"
            )
        rows: list[dict[str, Any]] = []
        pack: dict[str, Any] = {}
        judged: set[tuple[str, str]] = set()
        if args.pilot_capture:
            if not (args.pilot_pack and args.pilot_pool and args.pilot_need_groups):
                raise FlipRefused(
                    "--pilot-capture needs --pilot-pack --pilot-pool --pilot-need-groups"
                )
            rows, pack, judged = _stratum(
                args.pilot_capture,
                args.pilot_pack,
                args.pilot_pool,
                args.pilot_need_groups,
                "pilot",
            )
            llmk_rows = (
                load_capture([*args.pilot_capture, *args.pilot_llmk_capture])
                if args.pilot_llmk_capture
                else rows
            )
            for r in llmk_rows:
                r["stratum"] = "pilot"
            llmk_sel = select_llmk_n(
                llmk_rows,
                _sels(llmk_rows),
                pack,
                judged,
                params,
                qclass=_row_classes(params, llmk_rows),
            )
        else:  # a W9-F reading carries no pilot (PLAN-W9F43 section 1); r_llmk_fixed_n governs R-LLMK's N
            llmk_sel = {
                "chosen_n": None,
                "skipped": "no pilot stratum given (PLAN-W9F43 section 1: the pilot is not re-pooled)",
            }
        llmk_sel["report_only"] = True  # fold F3: r_llmk_fixed_n governs R-LLMK's N
        llmk_sel["fixed_n"] = params["r_llmk_fixed_n"]
        labelled: list[tuple[str, list[Path], Path, Path, Path]] = []
        if args.enru_capture:
            if not (args.enru_pack and args.enru_pool and args.enru_need_groups):
                raise FlipRefused("--enru-capture needs --enru-pack --enru-pool --enru-need-groups")
            labelled.append(
                ("enru", args.enru_capture, args.enru_pack, args.enru_pool, args.enru_need_groups)
            )
        for t, c, pl, ng, pk in w9f:
            if pk is None:  # unreachable: with_pack=True refuses a stratum without its pack
                raise FlipRefused(f"the {t} stratum needs --{t}-pack")
            labelled.append((t, c, pk, pl, ng))
        if labelled:
            from km.evalx.runner import PreregPinError, verify_prereg_pin

            try:
                pin = dict(verify_prereg_pin(args.prereg))
            except PreregPinError as exc:
                raise FlipRefused(
                    f"the en/ru and W9-F labels are read ONLY under a pinned PREREG: {exc}"
                ) from exc
        for tag, cap, pk, pool, ng in labelled:
            e_rows, e_pack, e_judged = _stratum(cap, pk, pool, ng, tag)
            if tag in W9F_STRATA:
                check_w9f_pairs(e_rows, tag)
            clash = {str(r["qid"]) for r in rows} & {str(r["qid"]) for r in e_rows}
            if clash:
                raise FlipRefused(f"qid collision between the strata: {sorted(clash)[:5]}")
            rows, pack, judged = rows + e_rows, {**pack, **e_pack}, judged | e_judged
        loaded = {str(r["stratum"]) for r in rows}
        check_loaded_strata(loaded, params)  # lane RCF (Fable RCB r1 MINOR-1 / MINOR-2)
        gated, gated_scope = gated_rules(loaded)
        report = {
            "tool": "eval/tools/oi341x_fliprules.py",
            "prereg": str(args.prereg),
            "prereg_pin": pin,
            "params": params,
            "strata": sorted({r["stratum"] for r in rows}),
            "gated_rules": list(gated),
            "gated_scope": gated_scope,
            "questions": len(rows),
            "r_llmk_selection_on_pilot": llmk_sel,
            "alignment_map": aln_rec,
            "family_map": fam_rec,
            "grouping_census": {
                pop: _grouping_census(pack, fn, census_keys[pop], lambda u: _unit_doc(u, shas))
                for pop, fn in sorted(groupings.items())
            },
            "translation_family_treatment": (
                f"{FAMILY_COLLAPSED}: a relevant unit is grouped with its ALIGNED copies in other documents "
                f"({'--alignment-map ' + aln_rec['sha256'] if aln_rec else 'NO alignment map: the population reads UNREADABLE'}); "
                f"R-LLMK {params.get('r_llmk_family_collapsed', 'required')}, R-POOL / R-COUNT report-only. "
                f"{FAMILY_DOCUMENT_BOUND} (document-level family map, "
                f"{'--family-map ' + fam_rec['sha256'] if fam_rec else 'not given'}): REPORT-ONLY everywhere. In "
                f"{FAMILY_COLLAPSED} two units of one document share a group only when the map BRIDGES both to a copy in "
                f"another document (a passage split across chunk atoms, or judged twice); in {FAMILY_DOCUMENT_BOUND} two "
                "units of one document never merge. on_pair and all_judged count every language copy as its own unit "
                "(lane rule 25)"
            ),
            "rules": read_rules(
                rows,
                pack,
                judged,
                params,
                llmk_n=llmk_sel["chosen_n"],
                sel_arm=args.sel_arm,
                groupings=groupings,
            ),  # fmt: skip
            "note": (
                "REPORT-ONLY recommendations; the direction clause's sign-flip null is printed beside it and is not "
                "small at these sizes — the worse-set clause is load-bearing. (c) headroom is pilot-only under design B."
            ),
        }
    except FlipRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: v.get("reading") for k, v in report["rules"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
