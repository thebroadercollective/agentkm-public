"""OI-192 — the Fable-silver -> ``km.strata_gates`` PROMOTION writer (D-IMPL-240 A4).

**Owner ruling (session 67, 2026-09-04):** a Fable-silver real-corpus reading MAY light a cell,
with the trust column recorded on the row and rendered by ``km status``; the promotion carries
the SAME ``n >= 150`` + pre-registered-rule conditions D-IMPL-235 sets for the DEMOTION
instrument.

**THE RULE IS RULED AND, SINCE 2026-09-10 (E-final §G.6.2), REGISTERED — :data:`RULES` holds exactly it.** The owner
pinned shape (i) MATCHED CONTROL at session 78 (D-IMPL-273): *a cell lights iff its Fable-silver
reading is not more than δ = 0.10 below the CONTROL — the best measured FIRST-CLASS cell of the
same ``source_type``, falling back to the corpus-wide first-class median — with n >= 150 on both
denominators.* That rule is BUILT here as the module constant :data:`MATCHED_CONTROL_V1` and, since
2026-09-10 (E-final §G.6.2, commit against pack sha ``51a06730…``), it is the ONE entry in
:data:`RULES` — ruling O5's own pre-registered commit, landed once the stratified pack existed
(OI-298). Any other ``rule_id`` (or a blank one) still refuses at refusal 4: the table is closed,
and a second rule is a new id with its own PREREG section.

*What was rejected, and why it stays rejected:* an ABSOLUTE floor on the deterministic matcher
fails construct validity (c) and (d) and would have to be report-only — no floor near
``[gates].extraction_f1_min = 0.75`` is reachable on this instrument, and on the only real
known-better/known-worse pair available (the E6 round-1b arms) the metric does not separate them
consistently, a pair the owner ruled a wash. There is therefore **no fallback floor anywhere in
this module**: a row with no usable control is REFUSED (§2.4), never defaulted.

**Why this is a writer at all, given the rule is owed.** The refusals, the trust label, the
``evidence`` denominators and the crossing/sweep integration are the parts that have to exist
BEFORE the E-final leg runs, and they are the parts that are expensive to get right under time
pressure. Landing them pre-reset is what the sitting put on the pre-reset list.

Ten refusals, each because the alternative is a silent lie (mirroring
:func:`km.claims.spot_check.write_spot_check_rows`, which is the demotion twin). Refusal 2 was
STRUCK by D-IMPL-273 and its number is left standing rather than renumbering nine refusals that
are cited by number in the pre-registration, the tests and the addendum:

1. **under-powered cell -> NO ROW.** Note the deliberate ASYMMETRY with the demotion
   instrument: there, an under-powered cell writes *passing* rows because passing is the
   do-nothing direction; here **passing is the act**, so the fail-safe default is no row at
   all. Getting this backwards would let a three-fact cell light itself.
2. ~~**``html``/``other`` refused**~~ — **STRUCK by owner ruling D-IMPL-273 term (i)** (session
   78): an html/other promotion is written and read like any other (R-147-198: the type decides no
   trust; a promotion speaks for its LANGUAGE, ``km.claims.strata``).
3. **stale run id refused** — the id must carry the live ``EXTRACTOR_VERSION`` as a
   colon-delimited field, so ``km.claims.strata``'s staleness filter (extended to ``silver_%``
   by A4-2) recognises the row as current.
4. **unknown ``rule_id`` refused** — :data:`RULES` is a closed dict in CODE, not a config key:
   ``km.config`` is admin-editable and ``effective_config`` overlays ``km.toml``, so a bar
   living there is a bar an admin can move after seeing the numbers.
5. **unknown metric refused** — :data:`PROMOTION_METRICS` only.
6. **pack sha mismatch refused** — the sha of the silver file actually scored is recorded in
   ``evidence``, and a promotion that cannot name its pack is a promotion nobody can re-derive.
7. **monotone trust** — inherited from :func:`km.claims.spot_check.upsert_gate_row`: a silver
   run may never overwrite a ``human-gold`` row under the same primary key.
8. **no bar, no reading** (review fold round 2, F1) — a row with no ``measured`` (or a
   non-finite one — fold round 3, F10: a ``NaN`` reading is "no measurement" wearing a number,
   and an infinite one clears every bar), or a rule whose
   :attr:`PromotionRule.threshold_for` yields no usable bar, is refused. This is the
   refusal the other seven rested on without saying so: ``km.strata_gates.marginal`` is
   GENERATED under ``threshold IS NOT NULL``, so a bar-less passing row reads **lit** and the
   margin guard never sees it. Its non-model half is the DDL —
   ``strata_gates_silver_needs_bar`` in migration 0041 — because a refusal in this module is
   only as strong as the next caller's reading of this docstring (D-IMPL-191).
9. **both promotion metrics, or neither** (closes L1 F13). A batch in which any target cell
   does not carry a row for EVERY member of :data:`PROMOTION_METRICS` is refused. D-IMPL-235's
   demotion rule R-2 is explicitly both-metrics (one verdict written to both rows) and the
   ruling says "the SAME conditions"; without this, the cell verdict —
   :func:`km.claims.strata.cell_degrading`, ``any(NOT passing OR marginal)`` over the rows that
   EXIST — lights a cell off a single passing row. (Wording corrected at OI-339, session 81:
   the scalar SQL aggregate once called ``cell_state`` became the cell's ROWS reduced in Python,
   so the trust ladder could be enforced. The reasoning is unchanged and holds in every lever
   state — and under ``[strata].t1_retire_on_silver`` a one-metric promotion would be worse
   still, because an adequately-pooled LIT silver row now also SUPERSEDES the cell's T1 rows.)
10. **a ``und``/``mixed`` TARGET is refused.** They are frame-only labels — an abstention and an
    en/ru rollup — that no tier places (``km.claims.strata``), and no first-class control "of
    the same language family" exists for them. A promotion of an abstention is not a reading.
    Fail-safe: ``und``, and ``mixed`` until every first-class language is trusted, stay advisory.
    *Note what is NOT refused: a FIRST-CLASS target.* Owner ruling O1 is PERMISSIVE — upgrading
    claim-eligible en/ru cells from ``T1-transferred`` to ``fable-silver-real`` is the
    instrument's present-day job. What stops a first-class cell being its own control (and so
    reading ``measured - control == 0``, a bar that cannot be failed) is the SCORER's
    self-exclusion, which is a mechanism with a test, not a hygiene preference.
11. **a FAILING row whose control pool is too thin** (power condition P1, controller-adopted for
    owner read at the pre-registration). A row with ``passing == False`` whose ``control_pool_n``
    is below its BRANCH's threshold (:func:`min_control_pool_for_fail` — **matched 2, median 3**
    under owner ruling 16) is refused: a DEGRADE whose bar rests on too few powered cells is not
    a reading anyone can audit, and on a realistic pack that "median" is one cell wearing the
    word. The matched branch takes the LOWER term because its control is like-for-like and its
    pool ceiling is 2; under a flat 3 it could never write a FAIL at all. Below the
    threshold the FAIL direction is REPORT-ONLY; a PASSING row still writes from any pool size,
    because what a lit row adds is the recorded ``trust``. ABSENT ``control_pool_n`` counts as ZERO and an
    absent ``control_branch`` takes the STRICTER threshold — absent means thin, never
    permissive. Placed AFTER :func:`_decide` has derived ``passing`` for the whole batch, because
    only ``_decide`` may decide it. The harness (``eval/tools/silver_strata_score.py``) skips
    such rows with reason ``fail-report-only`` through the registered rule's own
    ``threshold_for`` and :func:`km.claims.strata_margin.float32`, so it never becomes a second
    verdict engine — but the WRITER is the mechanism (D-IMPL-191).

    **11a — and the pool SIZE must agree with the POOL** (code review M2). Refusal 11 reads an
    integer the CALLER supplied, so on its own it trusts the very caller it exists for: one
    bypassing the harness could send ``control_pool_n=3`` over a one-member ``control_pool`` and
    buy the degrade P1 forbids. Any row carrying BOTH keys is refused when they disagree. It
    gates on internal CONSISTENCY and never on pool size, so it applies to LIT rows too —
    ``evidence.control_pool`` is written for them as well, and a lying pool size makes their bar
    just as un-derivable — without touching "a LIT row writes from any pool size".

    **11b — and the stated BRANCH must agree with the POOL's composition** (code review N3).
    Ruling 16 made ``control_branch`` load-bearing for P1: with the matched term at 2 and the
    median's at 3, labelling a two-member MEDIAN pool ``A-matched`` buys exactly the degrade the
    median term forbids — 11a's attack moved one string over. The branch DEFINES the pool, and
    every member names its cell as ``"<source_type>/<language>"``, so the check is available:
    an ``A-matched`` pool whose members are not all of the TARGET's ``source_type`` is refused,
    a ``B-median-*`` pool holding an ``html``/``other`` member is refused (ruling O2 excludes
    them), and any pool containing the target itself is refused (self-exclusion). **The harness
    cannot emit such a row** — ``resolve_controls`` builds both pools from the branch it just
    selected — so this is a caller-trust check with no behaviour change, and there is
    deliberately NO harness twin for it: a mirror would be a second implementation of a
    condition the harness satisfies by construction.

12. **a TARGET language the owner trusts BY RULING is refused** (owner rulings R-143-76 / R-143-77 / R-143-80;
    lane s143-trustrule, review D1 (b) + m3). A language in km.toml ``[strata].trusted_by_ruling`` is canonical with
    no gate row and "its figures are reported and change nothing"; a recorded row governs its cell (rows first), so
    a promotion row — PASSING or FAILING — would make a parity figure decide how its facts are shown. The reading is
    still computed and reported by the harness; it is never WRITTEN. The whole batch refuses here, before any row is
    written (the per-row refusal in :func:`km.claims.spot_check.upsert_gate_row` is the last line behind it). The
    harness withholds such cells AT ITS WRITE SITE with reason ``ruling-trusted`` (``withhold_ruling_trusted``), so
    a mixed en / ru / zh pack still writes its other cells; its DRY assembly stays a pure reading, so the figure is
    still computed. Only a ``human-gold`` row may govern such a cell, and this instrument is never that.

**And the verdict is DERIVED, never accepted** (same review finding). The BAR comes from the
RULE — ``rule.threshold_for(row)``, so it lives in ``km.claims`` beside the refusals and not in
a scores file the harness computed — and ``passing`` is then arithmetic:
``float32(measured) >= float32(threshold)`` (both promotion metrics are higher-is-better; both
columns are ``real``, so the comparison is done on the values the row will actually hold). A
caller may still SEND ``threshold``/``passing``; if either disagrees with the rule the write is
refused rather than silently overwritten, because a caller that disagrees has a bug and
overwriting it hides the bug. "Passing is the act" is only true if nothing outside this module
can decide what passes.

⚠ **The OI-182 margin guard no longer applies to these two metrics.** From 0041 until
**migration 0044** ``silver_recall_floor``/``silver_precision`` were GUARDED
(:mod:`km.claims.strata_margin`), so a hairline silver pass was recorded ``lit-marginal`` and did
not light the cell — deliberate *while the rule was unpinned*. Owner ruling O4 (D-IMPL-273) moved
them to EXEMPT when the rule was pinned: ``silver-matched-control-v1`` carries its own δ = 0.10,
and a flat 0.01 pre-registered against ABSOLUTE bars at 0.75/0.85 is not commensurate with a
RELATIVE one. **δ = 0.10 is now the ONLY margin standing behind a silver row, and it is a
TRANSFERRED convention, not a measured noise floor** — see
``eval/packs/strata-silver/PREREG-strata-silver.md`` §5 and §8.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text

from km.claims.prompt import live_extractor_version
from km.claims.spot_check import run_id_carries_version, write_gate_rows
from km.claims.strata_margin import float32
from km.claims.strata_trust import Trust

__all__ = [
    "BRANCH_MATCHED",
    "BRANCH_MEDIAN_EMPTY",
    "BRANCH_MEDIAN_THIN",
    "FRAME_LABELS",
    "MATCHED_CONTROL_V1",
    "MIN_CELL_N",
    "MIN_CONTROL_POOL_FOR_FAIL_MATCHED",
    "MIN_CONTROL_POOL_FOR_FAIL_MEDIAN",
    "PROMOTION_DELTA",
    "PROMOTION_METRICS",
    "RULES",
    "PromotionRule",
    "matched_control_bar",
    "min_control_pool_for_fail",
    "sha256_of_pack",
    "silver_run_id",
    "write_silver_gate_rows",
]

#: The two metrics a promotion writes. Both are EXEMPT from the OI-182 margin since migration
#: 0044 (owner ruling O4 — the pinned rule's own δ IS its margin), and both are subject to the
#: ``silver\_%`` staleness filter in ``km.claims.strata._CENSUS_SQL``.
PROMOTION_METRICS: tuple[str, ...] = ("silver_recall_floor", "silver_precision")

#: Frame-only language labels: an ABSTENTION (``und``) and a first-class ROLLUP (``mixed``). No tier
#: places them and no first-class control of "the same language family" exists for them, so they
#: are never promotion TARGETS (refusal 10). They remain perfectly good CONTROL-pool exclusions
#: on the scorer side for the same reason.
FRAME_LABELS: frozenset[str] = frozenset({"und", "mixed"})

#: The control BRANCH names, declared HERE rather than in the harness because refusal 11 reads
#: them off the row. ``eval/tools/silver_strata_score.py`` imports these, so the two sides cannot
#: drift into different spellings of the same branch.
BRANCH_MATCHED = "A-matched"
BRANCH_MEDIAN_THIN = "B-median-thin-pool"
BRANCH_MEDIAN_EMPTY = "B-median-empty-matched"

#: P1's FAIL-write threshold, in the WRITER (refusal 11) — **PER BRANCH**. A FAILING row DEGRADES
#: a cell; a degrade whose bar rests on fewer than this many powered cells is not auditable. LIT
#: rows are unaffected in either branch.
#:
#: **OWNER RULING 16 (2026-09-09): MATCHED = 2, MEDIAN = 3.** The two branches are not the same
#: instrument and their pools have different CEILINGS, which the code review measured:
#: ``[languages].first_class`` was ``{en, ru}`` at the ruling (``{en, ru, zh}`` since W8-5 G.6c,
#: which raises each ceiling below by one), so a MATCHED pool is "same source_type,
#: first-class, not the target" and tops out at **1** for a first-class target and **2** for a
#: supported-language one. Under a flat ≥ 3 — P1 as first adopted — **branch A could never write
#: a FAIL at all**, and the ruled design would degrade only where its control is WEAKEST (the
#: median branch, whose cross-population bar the pre-registration already marks WEAK). The
#: matched branch's control is LIKE-FOR-LIKE (same pack, same source type, first-class), so it
#: needs less power to be auditable, not more.
#:
#: The two consequences the ruling pins, and both carry a test:
#:
#: (a) a SUPPORTED-language target (e.g. ``html/de``) on the matched branch may FAIL only when
#:     its matched pool holds **≥ 2** powered same-type first-class cells (``html/en`` AND
#:     ``html/ru``) and it reads more than δ below the **best** of them — the existing
#:     one-winning-cell rule (O3) is unchanged;
#: (b) a FIRST-CLASS ``en``/``ru`` target's matched pool is at most **1** (the other first-class
#:     language), so it **never fails on the matched branch** — report-only, always.
#:
#: A LIT row is unaffected in either branch and writes from any pool size.
MIN_CONTROL_POOL_FOR_FAIL_MATCHED = 2
MIN_CONTROL_POOL_FOR_FAIL_MEDIAN = 3

_BRANCH_MIN_POOL: dict[str, int] = {
    BRANCH_MATCHED: MIN_CONTROL_POOL_FOR_FAIL_MATCHED,
    BRANCH_MEDIAN_THIN: MIN_CONTROL_POOL_FOR_FAIL_MEDIAN,
    BRANCH_MEDIAN_EMPTY: MIN_CONTROL_POOL_FOR_FAIL_MEDIAN,
}


def _EXEMPT_SOURCE_TYPES_FOR_POOL() -> frozenset[str]:  # noqa: N802 — a constant by intent
    """The source types ruling O2 excludes from the MEDIAN pool, read lazily.

    Which cells may sit in a median CONTROL pool, not which cells may be promotion TARGETS.
    Imported inside the call: ``km.claims.strata`` imports this module lazily too.
    """
    from km.claims.strata import EXEMPT_SOURCE_TYPES

    return EXEMPT_SOURCE_TYPES


def min_control_pool_for_fail(branch: str | None) -> int:
    """P1's threshold for ONE row's branch.

    An ABSENT or unrecognised branch takes the STRICTER of the two — the same fail-safe reading
    as an absent ``control_pool_n`` counting as zero. A row that cannot say which population its
    bar came from is not a row anyone can audit a degrade from.
    """
    if branch not in _BRANCH_MIN_POOL:
        return max(MIN_CONTROL_POOL_FOR_FAIL_MATCHED, MIN_CONTROL_POOL_FOR_FAIL_MEDIAN)
    return _BRANCH_MIN_POOL[branch]


#: The ruling's "SAME n >= 150 conditions as the demotion instrument", as a MECHANISM rather
#: than a sentence: a test pins this equal to ``eval/tools/lang_spot_check.MIN_CELL_N``.
MIN_CELL_N = 150

#: Revision of the promotion INSTRUMENT, stamped into the run id beside the extractor version
#: (the ``TIER_MODEL_REVISION`` analogue) so a change to the WRITER can be told apart from a
#: change to the prompt or to the rule. Review F7: it used to reach only the audit ref while
#: this comment claimed the run id, so :func:`silver_run_id` now carries it as a sixth field —
#: the staleness filter is field-position-agnostic (it matches ``:<version>:``), so widening
#: the id is safe and makes the sentence true.
PROMOTION_MODEL_REVISION = "silver-promote-r0"


@dataclass(frozen=True)
class PromotionRule:
    """A pre-registered promotion rule: what it decides, and where it is written down.

    ``prereg`` is a repo-relative path to the pre-registration document; a rule whose
    pre-registration is not in the repo is not pre-registered.

    :attr:`threshold_for` is **the decision** (review fold round 2, F1). It receives one row —
    ``measured``, the denominators, and whatever else the scorer recorded (``control``,
    ``kind_mix``, ``chunks``) — and returns the bar that row must clear, so BOTH pre-registered
    shapes the recon puts to the owner fit without changing this module: an absolute floor
    (``lambda row: 0.45``) and a matched control (``lambda row: row["control"] - 0.10``). It
    returns ``None`` only to say "this rule has no bar for this row", which is refusal 8 — never
    a licence to write an unbarred row.

    The bar lives HERE, in ``km.claims``, and not in the scores file: a number the harness
    computed is a number the harness can recompute, and ``km.config`` is admin-editable.
    """

    rule_id: str
    prereg: str
    describe: str
    threshold_for: Callable[[Mapping[str, Any]], float | None]


#: δ, pinned by owner ruling D-IMPL-273 and equal to the DEMOTION instrument's
#: ``eval/tools/lang_spot_check.PARITY_DELTA`` by test — the ruling's "the SAME conditions" as a
#: mechanism rather than a sentence. **TRANSFERRED, not measured here:** nothing in this project
#: has measured a noise floor for ``measured - control`` on this instrument, so D-IMPL-253's
#: warning about the 0.01 margin (*"a pre-registered CONVENTION, not a measured noise floor"*)
#: applies to 0.10 with equal force. After migration 0044 it is the ONLY margin behind a silver
#: row.
#:
#: ⚠ *Previously (corrected 2026-09-11, session 80, finding E-53):* "…and on the frozen E5 pack
#: the smallest surviving margin is 0.0168 — δ is the decider." That reading is E5-PACK text. On
#: the REGISTERED pack (``eval/silver/strata-efinal/``, sha ``51a06730…``, 2026-09-10) the two
#: thinnest written margins are ``html/ru`` ``silver_recall_floor`` **+0.0097** and
#: ``standard/ru`` ``silver_precision`` **+0.0033** — both inside the 0.01 the 0044 exemption
#: removed. δ = 0.10 is still the only margin behind those rows; see
#: :mod:`km.claims.strata_margin` for the full correction and why ruling O4 is unaffected.
PROMOTION_DELTA: float = 0.10


def matched_control_bar(row: Mapping[str, Any]) -> float | None:
    """The bar for ONE row: ``control - PROMOTION_DELTA``, or ``None`` when there is none.

    Arithmetically identical to the pre-registered lambda ``row["control"] - 0.10`` on every row
    that HAS a control. The difference is only in what happens when one is absent, and that
    difference is the point: the literal lambda raises ``KeyError``, which is a crash rather than
    one of this module's refusals, while :func:`_decide` is written to turn a ``None`` bar into
    refusal 8 with an explanatory message.

    **NEVER a default and NEVER an absolute floor.** A promotion whose bar did not come from a
    measured first-class control is not this rule's verdict, and PREREG §4 records that an
    absolute floor on this instrument fails construct validity (c) and (d) — re-introducing one
    here as a silent fallback would be that failed criterion wearing the matched control's name.
    """
    control: Any = row.get("control")
    # A bool is an int in Python, so ``float(True) == 1.0`` would sail through as a "control" of
    # 1.0 and hand back a bar of 0.90. Refused explicitly rather than coerced.
    if control is None or isinstance(control, bool):
        return None
    try:
        value = float(control)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value - PROMOTION_DELTA


#: Shape (i), MATCHED CONTROL — owner ruling **D-IMPL-273** (session 78, 2026-09-09), whose terms
#: are pinned verbatim in ``eval/packs/strata-silver/PREREG-strata-silver.md`` §8.
#:
#: **Deliberately NOT in :data:`RULES`** (binding A4-1 + ruling O5): the table stays EMPTY until
#: the E-final sitting registers it in its own pre-registered commit — once the stratified pack
#: exists (OI-298) — so every promotion still refuses at refusal 4 today and that refusal is
#: still the DEFAULT path. Registration is ONE line, and it is the only line that commit adds to
#: this module::
#:
#:     RULES[MATCHED_CONTROL_V1.rule_id] = MATCHED_CONTROL_V1
#:
#: The id is **versioned on purpose**: the PREREG's no-edit clause freezes §2–§5 and §8 for a
#: NAMED rule, so any change to the matcher, the denominators, the power condition, the control
#: algorithm, the branch rule or δ is a new id (``…-v2``) plus a new PREREG section. The id also
#: lands inside ``eval_run_id`` (:func:`silver_run_id`), so a row can always name the rule that
#: decided it.
MATCHED_CONTROL_V1: PromotionRule = PromotionRule(
    rule_id="silver-matched-control-v1",
    prereg="eval/packs/strata-silver/PREREG-strata-silver.md",
    describe=(
        "MATCHED CONTROL (D-IMPL-273): a cell lights iff its Fable-silver reading is not "
        "more than 0.10 below the CONTROL — the best measured FIRST-CLASS cell of the same "
        "source_type OTHER THAN ITSELF; the corpus-wide first-class MEDIAN over the "
        "claim-eligible source types when that matched pool is EMPTY, or (ruling 8) when an "
        "html/other target's same-type pool holds fewer than two other powered cells — with "
        "n_silver >= 150 and n_claims >= 150 on BOTH the target and the control. The bar is "
        "control - 0.10, per metric, and both PROMOTION_METRICS must be present. A cell with "
        "no control is REFUSED, never defaulted, and a FAILING row is written only when its "
        "control pool holds at least the branch's minimum powered cells — MATCHED 2 / MEDIAN 3 "
        "(owner ruling 16) — below which the FAIL is report-only. Targets include "
        "first-class and html/other cells; und/mixed are "
        "refused. A LIT cell asserts PARITY with a first-class cell of the same pack, NOT "
        "extraction quality: it lights cells relative to a corpus whose absolute quality is "
        "unmeasured."
    ),
    threshold_for=matched_control_bar,
)

#: **EMPTY, on purpose** (binding A4-1). The owner pins the rule at E-final's pre-registration.
#: Every promotion therefore refuses at refusal 4 today, and that refusal is the DEFAULT path —
#: not a flag, not a config value, not something an empty string or a typo can slip past
#: (``_resolve_rule`` refuses ``""``/``None`` before it looks anything up).
RULES: dict[str, PromotionRule] = {}
#: REGISTERED at the E-final sitting (session 79, 2026-09-10, D-IMPL-273 ruling O5 executed): the ONE line the
#: pre-registration promised, added once the stratified pack existed — `eval/silver/strata-efinal/silver-final.jsonl`,
#: sha256 51a067303b669719e70bab2ae749ee6d913affb4e76e4f6e043f186ac82d362d (8 tranche-1 cells, 2,933 fact labels).
RULES[MATCHED_CONTROL_V1.rule_id] = MATCHED_CONTROL_V1


def sha256_of_pack(path: Path | str) -> str:
    """sha256 of the silver file that was actually scored."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def silver_run_id(
    pack_sha: str, day: str, *, rule_id: str, extractor_version: str | None = None
) -> str:
    """``silver-real:<pack sha[:12]>:<YYYY-MM-DD>:<extractor version>:<rule id>:<revision>``.

    Same colon-delimited shape as :func:`km.claims.spot_check.spot_check_run_id`, because the
    same SQL staleness filter has to recognise the version field in it (by delimiters, not by
    position — so the trailing :data:`PROMOTION_MODEL_REVISION` field review F7 asked for costs
    nothing).
    """
    if extractor_version is None:
        extractor_version = live_extractor_version()  # D-383: the live version, at call time
    return (
        f"silver-real:{pack_sha[:12]}:{day}:{extractor_version}:{rule_id}"
        f":{PROMOTION_MODEL_REVISION}"
    )


def _resolve_rule(rule_id: str | None) -> PromotionRule:
    """Refusal 4, isolated so the reviewer can see it cannot be bypassed."""
    if not rule_id or not str(rule_id).strip():
        raise ValueError(
            "a promotion needs a pre-registered rule_id; an empty or blank one is not a rule. "
            "km.claims.silver_promote.RULES is a CLOSED table (D-IMPL-240 A4, binding A4-1) holding "
            "only the rule(s) the owner pinned at the E-final sitting; name one explicitly. "
            "See eval/packs/strata-silver/PREREG-strata-silver.md §8."
        )
    key = str(rule_id).strip()
    if key not in RULES:
        known = sorted(RULES) or ["(none registered)"]
        raise ValueError(
            f"unknown promotion rule_id {key!r}; registered rules: {known}. The rule table is a "
            "closed dict in CODE, never a km.toml/km.config key — a bar an admin can edit after "
            "seeing the numbers is not a pre-registered bar."
        )
    return RULES[key]


def _decide(rule: PromotionRule, row: Mapping[str, Any]) -> tuple[float, float, bool]:
    """Refusal 8 + the derivation: ``(measured, threshold, passing)`` for ONE row.

    The bar is the RULE's (``threshold_for``); ``passing`` is arithmetic on the two float32
    values the ``real`` columns will hold. A ``threshold``/``passing`` the caller sent along is
    CHECKED against that, never trusted and never silently overwritten.
    """
    where = f"{row['source_type']}/{row['language']}/{row['metric']}"
    measured = row.get("measured")
    if measured is None:
        raise ValueError(
            f"row {where} carries no measurement: a promotion with no measurement is not a "
            "reading (refusal 8)"
        )
    try:
        measured = float(measured)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"row {where} has a non-numeric measured {row['measured']!r}") from exc
    if not math.isfinite(measured):
        raise ValueError(
            f"row {where} has a non-finite measured {row['measured']!r}: NaN is refusal 8's own "
            "case (no measurement), and writing it would record a FAILING row for a reading that "
            "never happened; an infinite reading clears every bar (review fold round 3, F10)"
        )

    bar = rule.threshold_for(row)
    if bar is None:
        raise ValueError(
            f"rule {rule.rule_id!r} yields no bar for {where}: a promotion with no bar is not a "
            "reading (refusal 8). km.strata_gates.marginal is GENERATED under "
            "`threshold IS NOT NULL`, so an unbarred passing row would read LIT and never meet "
            f"the OI-182 margin guard at all. The bar is the rule's decision — see {rule.prereg}"
        )
    try:
        bar = float(bar)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"rule {rule.rule_id!r} returned a non-numeric bar {bar!r}") from exc
    if not math.isfinite(bar):  # NaN / infinity — same test as the measured side (F10)
        raise ValueError(f"rule {rule.rule_id!r} returned a non-finite bar {bar!r} for {where}")

    stated = row.get("threshold")
    if stated is not None and float32(stated) != float32(bar):
        raise ValueError(
            f"row {where} states threshold {float(stated)!r} but rule {rule.rule_id!r} says "
            f"{bar!r}: the caller's bar disagrees with the rule. Refusing rather than "
            "overwriting — a caller that computes a different bar has a bug, and writing the "
            "rule's number over it would hide the bug"
        )

    # Both PROMOTION_METRICS are higher-is-better; a lower-is-better promotion metric would
    # need this line (and MARGIN_GUARDED_METRICS' abs()) revisited, which is why the metric
    # allow-list is closed (refusal 5).
    passing = float32(measured) >= float32(bar)
    stated_passing = row.get("passing")
    if stated_passing is not None and bool(stated_passing) != passing:
        raise ValueError(
            f"row {where} claims passing={bool(stated_passing)} but measured "
            f"{measured!r} vs the rule's bar {bar!r} is passing={passing}: the verdict is "
            "DERIVED here, not accepted from the caller (review F1). The harness computes "
            "`passing` for every powered cell; on this instrument passing is the ACT"
        )
    return measured, bar, passing


#: Keys the writer folds from the caller's row into ``km.strata_gates.evidence``. The eight
#: ``control_*`` / ``margin`` keys joined ``control`` at D-IMPL-273: **a bar whose provenance is
#: not on the row is a bar nobody can re-derive** — the same argument that put the denominators
#: in ``evidence`` at 0041. On the MEDIAN branch ``control_cell`` is null and the pool's member
#: readings are the only thing that can reproduce the statistic, which is why ``control_pool``
#: carries readings rather than names.
#:
#: ``matched_pool_n`` and ``median_pool_n`` joined at OWNER RULING RD (session 81, OI-339): the
#: READ-TIME retire rule in :mod:`km.claims.strata` asks whether the CELL has a control pool of
#: adequate breadth on EITHER branch, and a row that records only the branch the promotion
#: SELECTED cannot answer that. They are sizes only — the SELECTED branch's pool keeps carrying
#: its member readings in ``control_pool``, and the unselected branch's membership is not needed
#: to size it. They change nothing about the promotion: ``_decide`` never reads them, the branch
#: and the bar are still the pinned rule's, and refusal 11c only checks that they do not
#: CONTRADICT the row (a caller must not be able to buy a supersession with an integer, the
#: refusal-11a argument one field over).
_EVIDENCE_PASSTHROUGH: tuple[str, ...] = (
    "control",
    "control_source",
    "control_branch",
    "control_cell",
    "control_n_silver",
    "control_n_claims",
    "control_pool",
    "control_pool_n",
    "control_rank_key",
    "matched_pool_n",
    "median_pool_n",
    "margin",
    # OI-346 (W8-3 lane S), REPORT-ONLY and CARRIED, never consulted: the document-cluster CI,
    # the cluster SE of the margin, and whether |margin| < 1 SE. `_decide` and `threshold_for`
    # do not read them and no refusal checks them — attaching gate machinery to a noise
    # diagnostic is what D-IMPL-278 decision 1 forbids. A metamorphic test perturbs all three on
    # every cell and asserts the verdict, the bar and the skip table are byte-identical.
    "ci",
    "margin_se",
    "margin_report_only",
    "kind_mix",
    "chunks",
)

#: OI-497 (lane FC, session 111, controller call D2): ``kind <> 'visual'`` — a figure chunk carries its
#: caption's detected language (FC-1) but mints no claim (``extract.ELIGIBLE_KINDS``), so it is no
#: claim population; without the guard a figure-only cell passes a refusal meant for "a row about
#: nothing" (fail-open). Pinned by ``tests/integration/test_figure_chunk_population_guards.py``.
#: OI-627 (session 127): an OI-625 HARD-SPLIT piece (an over-cap span of an OCR-failure page cut by length) is
#: stored ``extract_eligible = false`` one-way, so it mints no claim either -- same rule, excluded. ``hard_split`` is not a
#: column: its carrier is ``documents.meta.chunk_hard_split.seqs`` (written in the chunk stage transaction, REPLACE), read
#: on the document row the query already joins. Pinned by ``tests/integration/test_hard_split_chunk_tallies.py``.
_CELL_CHUNKS_SQL = text(
    "SELECT count(*) AS n FROM km.chunks ch JOIN km.documents d USING (doc_id)"
    " WHERE d.source_type::text = :source_type AND ch.language = :language"
    "   AND NOT ch.graphic_dropped AND ch.kind <> 'visual'"
    "   AND NOT COALESCE(d.meta->'chunk_hard_split'->'seqs' @> to_jsonb(ch.seq), false)"
)


def write_silver_gate_rows(
    conn: Any,
    rows: list[dict],
    *,
    eval_run_id: str,
    rule_id: str,
    pack_sha256: str,
    actor: str = "system",
) -> list[dict]:
    """Write a Fable-silver PROMOTION, or refuse. Returns the crossing list.

    ``rows`` are ``km.strata_gates`` row dicts carrying the cell, the metric, the ``measured``
    value and the denominators ``n_claims``/``n_silver`` (what the ``n >= 150`` condition is
    about). They do **not** carry the verdict: ``threshold`` comes from the RULE and ``passing``
    is derived (:func:`_decide`); a row that states either has it CHECKED, not trusted. The
    denominators are moved into the row's ``evidence`` jsonb — the demotion instrument dropped its denominators as
    "reporting only" until 0041, which made its own power condition unauditable after the fact.

    Everything happens in the CALLER's transaction: the gate write, the crossing sweep enqueues
    (delegated to :func:`km.claims.spot_check.write_gate_rows`, never re-implemented) and the
    ``strata_gates.silver_promote`` audit row either all land or all roll back.
    """
    rule = _resolve_rule(rule_id)  # refusal 4 — today, always

    if not rows:
        raise ValueError("refusing an empty promotion: a write about no cells is not a reading")

    bad_metrics = sorted({r["metric"] for r in rows} - set(PROMOTION_METRICS))
    if bad_metrics:  # refusal 5
        raise ValueError(
            f"unknown promotion metric(s) {bad_metrics}; expected {list(PROMOTION_METRICS)}"
        )

    # Refusal 2 (`html`/`other` refused) was STRUCK by D-IMPL-273 term (i). Nothing replaces it.

    frame = sorted({r["language"] for r in rows} & set(FRAME_LABELS))
    if frame:  # refusal 10
        raise ValueError(
            f"refusing a promotion on frame label(s) {frame}: `und` is an ABSTENTION and "
            "`mixed` a first-class ROLLUP — no tier places them (km.claims.strata) and no "
            "first-class control of the same language family exists for them, so a promotion "
            "of an abstention is not a reading. No row is the fail-safe direction: such text "
            "stays advisory (`mixed` canonical by owner ruling once every first-class language "
            "is trusted, R-147-198)."
        )

    from km.claims.strata import (  # late: strata -> this module
        TRUSTED_BY_RULING_KEY,
        trusted_by_ruling,
    )

    ruled = sorted({r["language"] for r in rows} & trusted_by_ruling())
    if ruled:  # refusal 12
        raise ValueError(
            f"refusing a promotion for language(s) {ruled} trusted BY OWNER RULING (km.toml "
            f"{TRUSTED_BY_RULING_KEY}; R-143-76 / R-143-77): their figures are report-only — a recorded row "
            "governs its cell, so a parity row, passing or failing, would decide how those facts are shown. "
            "Report the reading; only a human-gold row may be written for such a cell"
        )

    # Refusal 9 — both PROMOTION_METRICS or neither, per TARGET CELL (closes L1 F13).
    by_cell: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        by_cell.setdefault((row["source_type"], row["language"]), set()).add(row["metric"])
    partial = {
        cell: sorted(set(PROMOTION_METRICS) - metrics)
        for cell, metrics in by_cell.items()
        if set(PROMOTION_METRICS) - metrics
    }
    if partial:
        detail = ", ".join(
            f"{st}/{lang} is missing {missing}" for (st, lang), missing in sorted(partial.items())
        )
        raise ValueError(
            f"refusing a partially-measured promotion: {detail}. A promotion writes BOTH "
            f"{list(PROMOTION_METRICS)} for a cell or neither — D-IMPL-235's demotion rule R-2 "
            "is explicitly both-metrics (one verdict written to both rows) and the ruling says "
            "the SAME conditions. A one-metric batch LIGHTS the cell, because "
            "km.claims.strata.cell_degrading is any(NOT passing OR marginal) over the rows that "
            "exist (L1 F13) — and an adequately-pooled LIT silver row also SUPERSEDES the cell's "
            "T1-transferred rows under [strata].t1_retire_on_silver (OI-339)."
        )

    live = live_extractor_version()
    if not run_id_carries_version(eval_run_id, live):  # refusal 3
        raise ValueError(
            f"eval_run_id {eval_run_id!r} does not carry the live extractor version "
            f"{live!r} as a colon-delimited field; km.claims.strata would read the "
            "row as STALE and ignore it, so the promotion would claim coverage it does not have"
        )

    for row in rows:  # refusal 6
        if row.get("pack_sha256") not in (None, pack_sha256):
            raise ValueError(
                f"row {row['source_type']}/{row['language']}/{row['metric']} names pack "
                f"{row.get('pack_sha256')!r} but the promotion is for {pack_sha256!r}: a "
                "promotion nobody can re-derive from a named pack is not evidence"
            )

    # Refusal 1 — under-powered cells write NO ROW AT ALL. Note the asymmetry with the
    # demotion instrument (which writes PASSING rows for an under-powered cell, because there
    # passing is the do-nothing direction). Here passing IS the act.
    underpowered: dict[tuple[str, str], tuple[int, int]] = {}
    for row in rows:
        n_claims = int(row.get("n_claims") or 0)
        n_silver = int(row.get("n_silver") or 0)
        if n_claims < MIN_CELL_N or n_silver < MIN_CELL_N:
            underpowered[(row["source_type"], row["language"])] = (n_claims, n_silver)
    if underpowered:
        detail = ", ".join(
            f"{st}/{lang} (n_claims={nc}, n_silver={ns})"
            for (st, lang), (nc, ns) in sorted(underpowered.items())
        )
        raise ValueError(
            f"refusing an under-powered promotion: {detail}; both denominators must be at least "
            f"{MIN_CELL_N} (D-IMPL-240 A4 — the SAME n condition the demotion instrument sets, "
            "eval/tools/lang_spot_check.MIN_CELL_N). A cell too small to measure must produce NO "
            "ROW, not a passing one: passing is the ACT on this instrument"
        )

    # Refusal (empty population) — a row about a cell the store holds no chunks of is a row
    # about nothing. Same shape as the demotion instrument's `_LANG_CELLS_SQL` guard.
    empty: list[str] = []
    for cell in sorted({(r["source_type"], r["language"]) for r in rows}):
        n = conn.execute(
            _CELL_CHUNKS_SQL, {"source_type": cell[0], "language": cell[1]}
        ).scalar_one()
        if not n:
            empty.append(f"{cell[0]}/{cell[1]}")
    if empty:
        raise ValueError(
            f"cell(s) {empty} hold no chunks of that language: a gate row about a population "
            "the store does not contain is a row about nothing"
        )

    gate_rows: list[dict] = []
    for row in rows:
        measured, threshold, passing = _decide(rule, row)  # refusal 8 + the derivation
        evidence = {
            "n_claims": int(row["n_claims"]),
            "n_silver": int(row["n_silver"]),
            "pack_sha256": pack_sha256,
            "rule_id": rule.rule_id,
            "prereg": rule.prereg,
            "promotion_model_revision": PROMOTION_MODEL_REVISION,
        }
        for key in _EVIDENCE_PASSTHROUGH:
            if key in row:
                evidence[key] = row[key]
        gate_rows.append(
            {
                "source_type": row["source_type"],
                "language": row["language"],
                "stage": "extraction",
                "metric": row["metric"],
                "measured": measured,
                "threshold": threshold,
                "passing": passing,
                "evidence": evidence,
            }
        )

    # Refusal 11a — the stated pool SIZE must agree with the stated POOL (code review M2).
    # Without this, refusal 11 trusts a caller-supplied integer: the very caller it exists for —
    # one bypassing `assemble_promotion_rows` — could send `control_pool_n=3` over a one-member
    # `control_pool` and write the degrade P1 forbids. A bar whose stated pool size disagrees
    # with its stated pool is not auditable, so this is checked on EVERY row carrying both keys,
    # not only failing ones: `evidence.control_pool` is written for LIT rows too, and a lying
    # pool size is equally un-derivable there. It gates on internal CONSISTENCY, never on pool
    # size, so "a LIT row writes from any pool size" is untouched.
    inconsistent = sorted(
        {
            (
                f"{r['source_type']}/{r['language']}/{r['metric']}",
                int(src["control_pool_n"]),
                len(src["control_pool"]),
            )
            for r, src in zip(gate_rows, rows, strict=True)
            if src.get("control_pool") is not None
            and src.get("control_pool_n") is not None
            and int(src["control_pool_n"]) != len(src["control_pool"])
        }
    )
    if inconsistent:
        detail = ", ".join(
            f"{where} (control_pool_n={stated}, len(control_pool)={actual})"
            for where, stated, actual in inconsistent
        )
        raise ValueError(
            f"refusing a promotion whose stated control pool SIZE disagrees with its stated "
            f"POOL: {detail}. control_pool_n is what power condition P1 reads to decide whether "
            "a FAIL may be written, and control_pool is the only thing that makes the bar "
            "re-derivable — a row on which they disagree would let a caller bypassing the "
            "harness buy a degrade with an integer (code review M2)."
        )

    # Refusal 11b — the stated BRANCH must agree with the stated POOL's composition (code
    # review N3). Ruling 16 made `control_branch` load-bearing for P1: with the matched term at
    # 2 and the median's at 3, a caller bypassing the harness can label a 2-member MEDIAN pool
    # `A-matched` and write exactly the degrade the median term forbids — 11a's integer attack,
    # moved one string over. The branch DEFINES the pool's composition, and every member names
    # its cell as "<source_type>/<language>", so the writer already holds enough to check it.
    mislabelled: list[str] = []
    for r, src in zip(gate_rows, rows, strict=True):
        pool = src.get("control_pool")
        branch = src.get("control_branch")
        if not pool or branch not in _BRANCH_MIN_POOL:
            continue  # nothing to check, or an unknown branch already taking the strict term
        where = f"{r['source_type']}/{r['language']}/{r['metric']}"
        types = {str(m.get("cell", "")).rsplit("/", 1)[0] for m in pool}
        cells = {str(m.get("cell", "")) for m in pool}
        if f"{r['source_type']}/{r['language']}" in cells:
            mislabelled.append(f"{where}: the pool contains the TARGET itself (self-exclusion)")
        if branch == BRANCH_MATCHED:
            foreign = sorted(t for t in types if t != r["source_type"])
            if foreign:
                mislabelled.append(
                    f"{where}: branch {branch} but the pool holds member(s) of source_type "
                    f"{foreign}, not {r['source_type']!r}"
                )
        else:
            exempt_members = sorted(t for t in types if t in _EXEMPT_SOURCE_TYPES_FOR_POOL())
            if exempt_members:
                mislabelled.append(
                    f"{where}: branch {branch} but the pool holds OI-52-exempt member(s) of "
                    f"source_type {exempt_members}, which ruling O2 excludes from the median"
                )
    if mislabelled:
        raise ValueError(
            "refusing a promotion whose stated control BRANCH disagrees with its stated POOL: "
            + "; ".join(sorted(set(mislabelled)))
            + ". The branch decides P1's threshold (matched "
            f"{MIN_CONTROL_POOL_FOR_FAIL_MATCHED}, median {MIN_CONTROL_POOL_FOR_FAIL_MEDIAN}), "
            "so a mislabelled branch buys a degrade the real branch's term forbids — the same "
            "attack refusal 11a closes for the pool SIZE, one string over (code review N3)."
        )

    # Refusal 11c — the OWN-BRANCH pool size must be stated once, not twice differently (owner
    # ruling RD, session 81). `matched_pool_n` / `median_pool_n` exist so the READ-TIME retire
    # rule can ask about the branch the promotion did NOT use; nothing here reads them, which is
    # exactly why a caller bypassing `assemble_promotion_rows` could otherwise send
    # `median_pool_n = 99` beside a matched pool of 1 and buy a SUPERSESSION with an integer —
    # refusal 11a's attack, one key over, against a different consumer. The unselected branch's
    # size cannot be checked here (the writer never sees the pack's other cells), so this closes
    # what it can: the key naming the row's OWN branch must equal `control_pool_n`, which 11a
    # has already tied to the pool's actual membership.
    contradicted: list[str] = []
    for r, src in zip(gate_rows, rows, strict=True):
        branch = src.get("control_branch")
        key = "matched_pool_n" if branch == BRANCH_MATCHED else "median_pool_n"
        if branch not in _BRANCH_MIN_POOL or src.get(key) is None:
            continue
        if src.get("control_pool_n") is None or int(src[key]) != int(src["control_pool_n"]):
            contradicted.append(
                f"{r['source_type']}/{r['language']}/{r['metric']}: branch {branch} but "
                f"{key}={src[key]!r} while control_pool_n={src.get('control_pool_n')!r}"
            )
    if contradicted:
        raise ValueError(
            "refusing a promotion whose own-branch pool size is stated twice and differently: "
            + "; ".join(sorted(set(contradicted)))
            + ". `control_pool_n` IS that branch's pool size (refusal 11a ties it to the pool's "
            "membership), so a second, disagreeing statement of the same number is either a bug "
            "or an attempt to buy a read-time supersession with an integer (OI-339, ruling RD)."
        )

    # Refusal 11 — P1's WRITER TWIN, and it can only run HERE: it is about the FAIL direction,
    # and only `_decide` may decide what fails. `control_pool_n` is whichever pool actually
    # produced the bar (matched on branch A, median on branch B) and an ABSENT one counts as
    # ZERO: absent means thin, never permissive. The threshold is PER BRANCH
    # (:func:`min_control_pool_for_fail`); an absent branch takes the stricter of the two.
    thin = sorted(
        {
            (
                f"{r['source_type']}/{r['language']}/{r['metric']}",
                int(src.get("control_pool_n") or 0),
                str(src.get("control_branch")),
                min_control_pool_for_fail(src.get("control_branch")),
            )
            for r, src in zip(gate_rows, rows, strict=True)
            if not r["passing"]
            and int(src.get("control_pool_n") or 0)
            < min_control_pool_for_fail(src.get("control_branch"))
        }
    )
    if thin:
        detail = ", ".join(
            f"{where} (control_pool_n={n}, branch={branch}, needs >= {need})"
            for where, n, branch, need in thin
        )
        raise ValueError(
            f"refusing a FAILING promotion from a thin control pool: {detail} (power condition "
            "P1, D-IMPL-273). Below its branch's threshold the reading is REPORT-ONLY for the "
            "FAIL direction: a FAILING row DEGRADES the cell, and a degrade whose bar rests on "
            "too few cells is a bar nobody can audit — on a realistic pack a one-cell 'median' "
            "is a single cell wearing the word. A PASSING row still writes from any pool size, "
            "because it changes no claim state. An absent control_pool_n counts as ZERO and an "
            "absent control_branch takes the STRICTER threshold, both by design."
        )

    cells = sorted({(r["source_type"], r["language"]) for r in gate_rows})
    flips = write_gate_rows(
        conn, gate_rows, eval_run_id=eval_run_id, cells=cells, trust=Trust.SILVER_REAL
    )

    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, 'strata_gates.silver_promote', CAST(:ref AS jsonb))"
        ),
        {
            "actor": actor,
            "ref": json.dumps(
                {
                    "rule_id": rule.rule_id,
                    "prereg": rule.prereg,
                    "pack_sha256": pack_sha256,
                    "eval_run_id": eval_run_id,
                    "promotion_model_revision": PROMOTION_MODEL_REVISION,
                    "cells": [list(c) for c in cells],
                    "rows": len(gate_rows),
                    "flips": flips,
                }
            ),
        },
    )
    return flips
