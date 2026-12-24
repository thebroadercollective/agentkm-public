"""E6 validator — the pre-registered bars, as typed data (Task 10, design §1.5).

One bars file PER SERVING WINDOW (`bars_rel`) is the ONE place a numeric bar exists. This
module loads it into a typed object, hashes it, and refuses to hand out an unpinned one.

`[B1]`: the map is what lets a second pre-registration exist at all. A window's pin is anchored
by an annotated tag over THAT window's two files, and `check_git_freeze` refuses any later commit
touching them — so writing round 1b's numbers into (or renaming) the file `e6-pin-w1-ingestion`
froze would have made every future w1 render refuse. `bars-template.toml` is the never-canonical
shape a new window's file is copied from, and the file `SHIPPED_INERT` snapshots.

Why bars live in a file and not in the scorecard's code: "the bars were pre-registered" has to
be enforced by a NON-MODEL MECHANISM (D-IMPL-191), and a mechanism needs something to point at.
The file's sha256 is written into the FIRST candidate's arm record at ``arm-register``
(arms.py), and `scorecard.build` refuses when the file on disk no longer hashes to that value.
A bar edited after a candidate registered is therefore not "a judgement call at the sitting" —
it is an exit 4 with both shas printed.

Four separate things are checked in four separate places, deliberately:

* **`load`** — the file is well-formed AND self-consistent: every ``[tier2]`` entry is a
  ``{bound, kind, tolerance, file, metric, higher_is_better}`` row with a known kind, and
  ``abs-min``/``abs-max`` bounds carry tolerance 0 (the plan's rule: a hard floor/ceiling has no
  soft zone; a "one breach within tolerance" concession on an absolute maximum would be that
  maximum moving).
* **`sha256`** — what the freeze compares.
* **`require_pinned`** — the pin itself, raised as ``BarsUnpinned`` so the caller can decide
  between refusing and rendering a WITHHELD scorecard. (The scorecard renders WITHHELD: before
  the pre-execution review the bars are legitimately unpinned, and an operator who runs the
  scorecard then should get the tables plus a stated reason, not a traceback.)
* **`check_git_freeze`** — the freeze ANCHORED IN GIT, which is what makes it a freeze at all.

**Which metric a bound reads is part of the pin (`[M5]`).** Before the review fold, `bars.toml`
named the bound and `scorecard.py` decided — in a module constant the sha does not cover — which
JSON key that bound was compared on. Swapping ``per_type_accuracy`` for ``accuracy`` was
therefore a code edit that moved a pre-registered bar without moving its sha. Every ``[tier2]``
row now carries ``file``, ``metric`` and ``higher_is_better``; the scorecard reads them and
cross-checks the file it actually opened against the one the row declares.

**Placeholders cannot pass as pins (`[M4]`).** ``bars.toml`` ships DELIBERATELY INERT values —
a bound nothing can breach, a floor nothing can miss — so an unpinned file is never mistakable
for a pinned one. But ``pinned = true`` over a file where three rows were never touched is
exactly that mistake, and nothing detected it. `SHIPPED_INERT` records the shipped values;
`require_pinned` refuses a pin that still carries one unless it is named in
``[meta].deliberately_inert``, which makes leaving a bar inert a deliberate, written act.

Why git and not the sha alone (Fable review, session 68, blocker B1). The sha freeze lives in
``arms.json``, and ``arms.json`` lives in the RUN ROOT. So "edit a bar after the pin" cost an
attacker — or a tired operator — nothing: start a new run root, copy the incumbent directory in,
re-register both arms, and the edited file's sha is simply what the new record says it is. The
pin flag stays ``true`` the whole time. Three things close that:

1. The pin commit carries an **annotated tag** ``e6-pin-<window>``, whose name is recorded in
   ``[meta].pin_tag``. `check_git_freeze` refuses when any commit since that tag touched
   ``bars.toml`` or the overlay, or when either file is dirty in the working tree. A new run
   root does not un-commit an edit.
2. Both files must be the **canonical repo paths for that window** (`bars_rel` /
   `overlay_rel`). ``--bars /tmp/softer.toml`` was never compared to anything before; now a
   candidate registration and the scorecard both refuse a path that is not the window's.
3. ``[meta].pinned_commit`` is the pin commit's **PARENT** — a commit that exists when the value
   is written, so the field stops being decorative and circular — and it must be an ancestor of
   every candidate arm record's ``commit``. A candidate registered from a checkout that does not
   contain the pin is not a candidate measured against it.
"""

from __future__ import annotations

import math
import subprocess
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from model_validator import REPO_ROOT
from model_validator.common import WINDOWS, sha256_file

__all__ = [
    "BOUND_KINDS",
    "PIN_TAG_PREFIX",
    "SCHEMA2_SCOPE_GATED",
    "SCHEMA2_SCOPE_KEYS",
    "SCOPE_SCHEMAS",
    "SHIPPED_INERT",
    "SOAK_KEYS",
    "SOAK_SECTION_WINDOWS",
    "LEGACY_READER_WINDOWS",
    "TEMPLATE_BARS_REL",
    "TIER2_SCALARS",
    "TIER3_GATED",
    "Bars",
    "BarsInvalid",
    "BarsUnpinned",
    "Bound",
    "CeilingProbe",
    "GatedBar",
    "GitFreezeBroken",
    "METRIC_A_BOUND_KEY",
    "METRIC_A_BOUND_LABEL",
    "METRIC_A_BOUND_RULE_KEY",
    "METRIC_A_RULE_NUMERATOR",
    "DERIVED_BOUND_KEY",
    "Meta",
    "MetricABoundRule",
    "RULE_REQUIRED_WINDOWS",
    "UnknownWindow",
    "bars_rel",
    "derived_bound",
    "is_inert",
    "is_report_only",
    "window_of",
    "window_takes_scope_probe",
    "canonical_bars",
    "canonical_overlay",
    "check_git_freeze",
    "commit_of",
    "gated_bars",
    "inert_bounds",
    "is_ancestor",
    "is_canonical",
    "load",
    "overlay_rel",
    "pin_tag_for",
    "reader_rules_apply",
    "require_pinned",
    "sha256",
    "soak_missing",
    "soak_section",
    "template_bars",
]

#: The comparison kinds a ``[tier2]`` bound may declare. Each is stated in PREREG-e6.md §4 and
#: implemented once, in `scorecard.evaluate_bound` — never inline at a call site.
#:
#: * ``abs-delta``   — the BENEFIT-SIGNED delta (positive = candidate better) must be >= bound.
#: * ``abs-min``     — the candidate's own value must be >= bound.
#: * ``abs-max``     — the candidate's own value must be <= bound.
#: * ``ratio-max``   — candidate <= bound x incumbent.
#: * ``ratio-min``   — candidate >= bound x incumbent.
BOUND_KINDS = ("abs-delta", "abs-min", "abs-max", "ratio-max", "ratio-min")

#: Kinds for which a tolerance is meaningless by construction (plan Task 10): an absolute
#: floor/ceiling with a soft zone is just a different floor/ceiling.
_ZERO_TOLERANCE_KINDS = ("abs-min", "abs-max")

#: The ONLY bare scalars ``[tier2]`` may carry. Everything else in that section must be a bound
#: table, so a typo (``extraction_f1 = 0.8``) is `BarsInvalid` rather than a silently ignored row.
#:
#: ``min_decode_tps`` exists because the throughput LEG reads the floor while it runs
#: (`tier2._decode_floor`, L5-fix) and the SCORECARD reads it again as the
#: ``throughput_abs_floor`` bound. One number, two readers: `load` refuses a file where the two
#: disagree, so the leg can never pass a floor the scorecard then fails.
TIER2_SCALARS = ("min_decode_tps",)

#: The bound whose value ``[tier2].min_decode_tps`` must equal when both are present.
_ABS_FLOOR_BOUND = "throughput_abs_floor"

#: The tier-2 bound whose row is the SILENCE mechanism of a schema-2 ``[scope]`` (`[W1]`).
_SILENCE_BOUND = "realcorpus_floor"

#: The ``[scope].schema`` versions this reader understands.
#:
#: * **1** — window 1's rating (design section 1.5): symmetry + emission-recall floor + leakage
#:   ceiling, capped at MODERATE by the anchor. ``bars.toml`` is schema 1 and stays schema 1:
#:   the file is frozen by ``e6-pin-w1-ingestion`` and a re-render of that window must be
#:   unchanged.
#: * **2** — round 1b's rule 3 v2 (e6-round-1b-plan section 2.4 `[V4][W1]`): a CONJUNCTION of
#:   metric A (unscoped distinct-fact collisions), metric B (presence stability) and the
#:   ``realcorpus_floor`` row, with the anchor REPORTED and MODERATE retired.
SCOPE_SCHEMAS = (1, 2)

#: The ``[scope]`` keys a schema-2 file must carry. A pin missing one of them renders a rating
#: that raises `BarsInvalid` at the sitting instead of at the pin, which is the wrong end.
SCHEMA2_SCOPE_KEYS = (
    "schema",
    "metric_a_metric",
    "metric_a_bound",
    "metric_a_family",
    "metric_a_family_metric",
    "metric_a_family_leaf",
    "metric_a_family_bound",
    "metric_b_metric",
    "metric_b_bound",
    "anchor_delta_report_bound",
    "directional_family_n",
)

#: The schema-2 ``[scope]`` bars that GATE, and whether a HIGHER number is the STRICTER bar.
#:
#: The direction lives in code, not in the file, exactly as schema 1's does
#: (``symmetry_margin_over_incumbent`` has never carried a ``higher_is_better``): which way a
#: term of the design's own rating points is part of the SCHEMA, not a knob. What the file pins
#: is the number and the metric key it is read on `[M5]`.
#:
#: * ``metric_a_bound`` — the REQUIRED REDUCTION X in unscoped collisions per 100 scope-item
#:   claims (``incumbent - candidate >= X``). A bigger X is a stricter bar, and X cannot exceed
#:   the incumbent's own rate: that is what its ``ceiling_probe`` measures.
#: * ``metric_a_family_bound`` — N, an absolute CEILING on the candidate's collisions in the
#:   ``metric_a_family`` family. A smaller N is stricter, and N cannot go below the achievable
#:   floor its probe measures.
#: * ``metric_b_bound`` — a FLOOR on the candidate's presence stability. A bigger floor is
#:   stricter and cannot exceed the ceiling the probe reads off the incumbent's own emissions.
#:
#: **What each probe's ``value`` must BE, stated per bar so the probe lane cannot invert one in
#: silence (contract E, fold review MINOR `ceiling-direction-contract-for-ceiling-bars`).** The
#: refusal is `bound > value` for a stricter-is-higher bar and `bound < value` for the others,
#: so a ceiling-shaped bar's probe emits the ACHIEVABLE FLOOR, not the incumbent's own reading:
#:
#: * ``metric_a_bound`` (stricter high) — the incumbent's own unscoped collisions per 100
#:   scope-item claims: the largest reduction any candidate could deliver.
#: * ``metric_a_family_bound`` (stricter LOW) — the achievable FLOOR of that family's count
#:   under scope-everything, i.e. 0 unless the pack makes some collisions unavoidable. Emitting
#:   the INCUMBENT's family count (99 on w1) here would refuse every N below 99 and leave the
#:   family bound unpinnable — the opposite of what the probe is for.
#: * ``metric_b_bound`` (stricter high) — the incumbent's presence-stability point estimate.
#: * every ``[tier2]`` / ``[tier3]`` ceiling (``abs-max``, ``ratio-max``, and the ``abs-delta``
#:   floors read on the bound's own scale) — the FLOOR of what the arms can reach on that scale.
SCHEMA2_SCOPE_GATED: tuple[tuple[str, bool], ...] = (
    ("metric_a_bound", True),
    ("metric_a_family_bound", False),
    ("metric_b_bound", True),
)

#: Where a schema-2 file keeps the ``ceiling_probe`` sub-table of each GATED ``[scope]`` or
#: ``[tier3]`` bar: ``[<section>.ceiling_probe.<bar>]``. A ``[tier2]`` bound carries its own
#: probe INSIDE the bound table, because a bound there already is a table.
_SCOPE_PROBES = "ceiling_probe"

#: The ``[tier3]`` scalars that GATE, and whether a HIGHER number is the STRICTER bar.
#:
#: Both are CEILINGS (stricter is LOWER), so their probes emit the achievable FLOOR — see
#: `SCHEMA2_SCOPE_GATED`'s contract note. They are here because they are verdict-bearing:
#: ``[verdict].tier3_flag_blocks_swap`` makes either one a NO-SWAP on its own (plan section 2.7
#: marks tier-3 flags GATE = YES), and plan section 2.5's probe table gives them their own row
#: (``ceiling_probe tier3`` over the incumbent's ``tier3/census.json``). Leaving them out of
#: `gated_bars` let a 1b pin carry NO tier-3 probe at all while `require_pinned` passed and the
#: scorecard re-verified nothing — a hole in the construct-validity refusal on a bar that can
#: decide the verdict by itself.
TIER3_GATED: tuple[tuple[str, bool], ...] = (
    ("advisory_rate_delta_max", False),
    ("failed_jobs_max", False),
)

#: The keys a ``[tier2]`` bound table may carry. `load` REFUSES any other one `[Y8]`.
#:
#: Silently ignoring an unknown key is how a version skew becomes a moved bar: a 1b file
#: carrying ``languages = ["ru"]`` read by a build without that field gates EN as well — the
#: exact failure the selector exists to prevent — and a typo (``language = ["ru"]``) does the
#: same thing on a build that HAS it. Neither is visible in the sha, because both files are
#: byte-identical to the one that was pinned; only the reader differs.
_BOUND_KEYS = frozenset(
    {
        "bound",
        "kind",
        "tolerance",
        "file",
        "metric",
        "higher_is_better",
        "metric_fallbacks",
        "window",
        "languages",
        "ceiling_probe",
        "report_only",
        "construct_evidence",
    }
)

#: The keys ``[meta]`` may carry, refused the same way and for the same reason `[Y8]`.
_META_KEYS = frozenset(
    {
        "window",
        "pinned",
        "pinned_utc",
        "pinned_commit",
        "baseline_run",
        "overlay_sha256",
        "pin_tag",
        "baseline_scope_raw_sha256",
        "deliberately_inert",
        "ocr_pack_sha256",
    }
)

#: The keys a ``ceiling_probe`` sub-table carries (plan section 2.5 `[M10]`).
_PROBE_KEYS = frozenset({"script", "value", "arm", "utc"})

#: metric A's per-100 bar — the ONE bar the X RULE below is about.
METRIC_A_BOUND_KEY = "metric_a_bound"
METRIC_A_BOUND_LABEL = f"[scope].{METRIC_A_BOUND_KEY}"

#: The pinned X RULE's key, and the ONE numerator it may name (owner ruling S72 #2, PREREG
#: `PREREG-e6-1b.md` section 7.1 `[OPEN-3]`).
#:
#: Round 1b pins X as a RULE rather than a level: ``X = s x`` the INCUMBENT's own 1b
#: ``metric_a.unscoped_collisions_per100``, with ``s`` pre-registered in writing before either
#: arm runs. That makes `require_pinned`'s ceiling refusal an IDENTITY on this bar — the bound
#: IS a fraction of the probe's own value, so it can never exceed it — and a slipped decimal
#: (``0.04 x value``) or the wrong numerator (``0.40 x distinct_fact_groups_per100``) passes
#: every check the reader had. CLAUDE.md requires a zero-tolerance gate rule to name a
#: NON-MODEL mechanism, and a table in a report is not one, so the rule itself is pinned HERE,
#: the probe records the product it applied, and `scorecard._verify_ceiling_probes` recomputes
#: it. ``of`` is pinned rather than assumed because the whole point is that the numerator
#: cannot be swapped after the fact.
METRIC_A_BOUND_RULE_KEY = "metric_a_bound_rule"
METRIC_A_RULE_NUMERATOR = "metric_a.unscoped_collisions_per100"

#: The windows whose PRE-REGISTRATION pins X as a RULE rather than as a fixed level, so that a
#: ``pinned = true`` file of that window MUST carry `METRIC_A_BOUND_RULE_KEY` (owner ruling S72
#: #2; `PREREG-e6-1b.md` section 7.1; Fable round 3, observation 1).
#:
#: A WINDOW set, not a schema test and not a literal at the check site. Which FORM a window pins
#: is that window's pre-registration talking, and the two other windows have not pinned this one:
#: ``w1-ingestion`` is byte-frozen by its tag and schema 1 (its `[scope]` has no metric A at all,
#: and `load` refuses the rule key there), and ``w2-retrieval`` is schema 1 too. A future
#: schema-2 window pins whatever ITS PREREG says and joins this set — or does not — by an edit
#: here, which is a written act.
#:
#: What this does NOT change: the rule stays OPTIONAL to `load` (a schema-2 file without it is
#: well-formed) and is still absent from `SCHEMA2_SCOPE_KEYS`. The requirement is on the PIN.
RULE_REQUIRED_WINDOWS: frozenset[str] = frozenset({"w1b-ingestion"})

#: The keys a ``[soak]`` section may carry, and the ONLY ones — the load `soak.py`'s door
#: compares a window-2 ``soak.json`` against (`[OPEN-2]`, PREREG-e6-w2 section 8; the owner's
#: act 13). Unknown keys are refused for the same reason `[meta]`'s and `[scope]`'s are: a key
#: this reader ignores is a pre-registration nothing applies `[Y8]`.
#:
#: * ``generate_width`` — concurrent composer-shaped requests the soak holds on ``km-generate``.
#: * ``applied_load_floor`` — the APPLIED-LOAD floor as a RATE: completed generate requests per
#:   minute-under-load per width unit. The ingestion door's refusal 9 is the degenerate case of
#:   it ("``requests.extract == 0`` refuses"), and a rate rather than a count is what makes one
#:   pre-registered number readable against both a 0.5-minute dry run and a 120-minute soak.
#:   The required tally is ``ceil(floor x width x minutes)``, never below 1.
#: * ``attested_engines`` — how many of the window's aliases the DISPATCHER must report serving
#:   for the record to attest this plane. Derived from the snapshot at write time, never from
#:   the length of a flag (`soak.attested_serving_aliases`, round-3 F1's rule carried over).
#: * ``empty_answer_max_fraction`` — OI-409's pre-registered bound (owner act 13 / R6, session
#:   87). The generation soak tallies ``LLMEmptyAnswer`` SEPARATELY from transport failures,
#:   because at the production turn size a request can spend the whole reasoning budget on the
#:   trace and return empty at ``finish_reason: length`` — a property of the PROMPT SIZE the
#:   soak chose, not of whether the serve held. Refusal 7 (any non-zero ``requests.errors``)
#:   therefore keeps refusing TRANSPORT errors only, and the empty-answer share gets its own
#:   refusal against this bound. A FRACTION of ``requests.generate``, in ``(0, 1]``.
SOAK_KEYS: tuple[str, ...] = (
    "generate_width",
    "applied_load_floor",
    "attested_engines",
    "empty_answer_max_fraction",
)
_SOAK_KEYS = frozenset(SOAK_KEYS)

#: The `SOAK_KEYS` that are FRACTIONS of a tally and must therefore be ``<= 1``. "2.5 of the
#: requests may come back empty" is not a bound, and the generic positive-finite check below
#: cannot see that: every other soak key is a width, a count or a rate with no upper edge.
_SOAK_FRACTION_KEYS = frozenset({"empty_answer_max_fraction"})

#: The windows whose soak load is pre-registered HERE rather than in `soak.WINDOW_LOAD`.
#:
#: ``w1-ingestion`` / ``w1b-ingestion`` carry theirs as module constants (16 / 8 / 2, pinned in
#: `PREREG-e6-1b.md` section 9 refusals 8 and 10) and their files are byte-frozen by their tags,
#: so neither may grow a section. Window 2's four numbers are the OWNER's (act 13 / R6) and had no
#: home at all, which is the `[OPEN-2]` gap: a w2 soak either asserted ingestion widths against
#: an unserved ``km-extract`` or asserted nothing. `require_pinned` refuses a PINNED file of such
#: a window whose ``[soak]`` is incomplete — a pin that leaves the load unruled would freeze the
#: window with its precondition door reading no number at all.
SOAK_SECTION_WINDOWS: frozenset[str] = frozenset({"w2-retrieval"})

#: The probe key carrying ``s x value``. Legal on `METRIC_A_BOUND_KEY`'s probe and NOWHERE
#: else: on any other bar it would be a number nothing recomputes, inside a file whose sha says
#: it was pre-registered `[Y8]`.
DERIVED_BOUND_KEY = "derived_bound"

#: Decimal places the product is rounded to. Six, because the committed
#: ``eval/reports/session-71/e6/prereg/xn_derivation.py --probe-json`` has printed
#: ``round(s x value, 6)`` since S71 lane E5, and the operator copies ONE number into the pin:
#: a writer and a verifier rounding differently would disagree at `PROBE_REL_TOL` on any value
#: with more than six decimals, which is most of them.
DERIVED_BOUND_DECIMALS = 6


def derived_bound(s: float, value: float) -> float:
    """``s x value``, rounded exactly as the pin, the probe and the verifier all round it."""
    return round(float(s) * float(value), DERIVED_BOUND_DECIMALS)


@dataclass(frozen=True)
class MetricABoundRule:
    """The pinned X RULE: ``[scope].metric_a_bound`` = ``s`` x the probe's reading of ``of``.

    ``s`` is a bare POLICY CHOICE (PREREG section 7.1: "nothing measured makes it 0.40 rather
    than 0.3 or 0.5"), pre-registered so it cannot be tuned once a reading is seen. It lives in
    (0, 1]: ``s = 0`` is an inert bar written as a rule, and ``s > 1`` demands a reduction
    larger than the incumbent's own rate, which `require_pinned`'s ceiling refusal rejects.
    """

    s: float
    of: str


def _metric_a_bound_rule(scope: dict[str, Any], path: Path) -> MetricABoundRule | None:
    """Parse `METRIC_A_BOUND_RULE_KEY`, strictly. Absent is fine; malformed is `BarsInvalid`.

    OPTIONAL for every window and REQUIRED for none: window 1's ``bars.toml`` is byte-frozen by
    ``e6-pin-w1-ingestion`` and cannot gain a key to suit a reader `[N4]`, and a schema-2 file
    that pins a FIXED level instead of a rule is still a legal pin.
    """
    body = scope.get(METRIC_A_BOUND_RULE_KEY)
    if body is None:
        return None
    label = f"[scope].{METRIC_A_BOUND_RULE_KEY}"
    if not isinstance(body, dict):
        raise BarsInvalid(
            f"{path}: {label} must be a table {{s, of}}, got {type(body).__name__} — the X RULE "
            "is the mechanism that makes the pinned bound recomputable, not a scalar"
        )
    unknown = sorted(set(body) - {"s", "of"})
    if unknown:
        raise BarsInvalid(
            f"{path}: {label} carries unknown key(s) {unknown}; the rule is {{s, of}} and "
            "nothing else"
        )
    missing = sorted({"s", "of"} - set(body))
    if missing:
        raise BarsInvalid(f"{path}: {label} is missing {missing}")
    s = body["s"]
    if isinstance(s, bool) or not isinstance(s, int | float) or not math.isfinite(float(s)):
        raise BarsInvalid(f"{path}: {label}.s must be a finite number in (0, 1], got {s!r}")
    if not 0 < float(s) <= 1:
        raise BarsInvalid(
            f"{path}: {label}.s is {float(s)}; the pre-registered factor lives in (0, 1] — 0 "
            "asks for no reduction at all (an inert bar written as a rule) and more than 1 asks "
            "for a larger reduction than the incumbent's own reading, which its ceiling probe "
            "refuses"
        )
    of = body["of"]
    if not isinstance(of, str) or of != METRIC_A_RULE_NUMERATOR:
        raise BarsInvalid(
            f"{path}: {label}.of is {of!r}; the pre-registered numerator is "
            f"{METRIC_A_RULE_NUMERATOR!r} (PREREG section 7.1). Re-pointing the rule at another "
            "cell — `metric_a.distinct_fact_groups_per100` reads the same score and gives a "
            "different bound — is exactly the substitution the rule key exists to refuse"
        )
    return MetricABoundRule(s=float(s), of=of)


#: The SCHEMA-1 ``[scope]`` keys (window 1's design section 1.5 rating).
_SCHEMA1_SCOPE_KEYS = (
    "symmetry_metric",
    "symmetry_margin_over_incumbent",
    "emission_recall_floor_high",
    "anchor_delta_regression_bound",
    "directional_family_n",
)

#: Every key `[scope]` may carry, in EITHER schema — `load` refuses any other one, for the same
#: reason `[meta]` and a `[tier2]` bound table do `[Y8]`.
#:
#: `[scope]` was the last section still ignoring unknown keys, and it is the one where a typo is
#: most expensive: its bars are BARE SCALARS with no table around them, so
#: ``metric_a_famly_bound = 3`` reads as a `[scope]` row nobody gates on while
#: ``metric_a_family_bound`` goes missing — and the miss surfaces as a `BarsUnpinned` naming a
#: key the author believes they wrote, or (on a build predating the key) as no complaint at all.
#: Both schemas' key sets are known here, so a schema-1 file (w1's frozen `bars.toml`) and a
#: schema-2 file load unchanged; ``ceiling_probe`` is the sub-TABLE the gated scalars' probes
#: live in, and ``control_leakage_ceiling`` is carried by both schemas.
#:
#: `METRIC_A_BOUND_RULE_KEY` is LEGAL here and deliberately absent from `SCHEMA2_SCOPE_KEYS`:
#: that tuple is the REQUIRED set (`require_pinned` refuses a schema-2 pin missing any of it),
#: and the X rule is required of no window — w1's file is frozen and a fixed-level pin is still
#: a legal pin (owner ruling S72 #2). What is NOT optional is the pair: a file carrying the rule
#: must carry the probe's ``derived_bound``, and vice versa (`scorecard._verify_ceiling_probes`).
_SCOPE_KEYS = frozenset(
    set(SCHEMA2_SCOPE_KEYS)
    | set(_SCHEMA1_SCOPE_KEYS)
    | {_SCOPE_PROBES, "control_leakage_ceiling", "schema", METRIC_A_BOUND_RULE_KEY}
)

#: The ONE path a pinned bars file may live at PER WINDOW, and the ONE path its comparator may
#: live at. `--bars /elsewhere` was never compared to anything (Fable B1); both sides refuse it.
#:
#: Per window, not global (`[B1]`/`[V5]`, e6-round-1b-plan section 2.6). A second
#: pre-registration had nowhere to land: writing round 1b's numbers into `bars.toml` is a commit
#: after `e6-pin-w1-ingestion` touching a frozen path, so `check_git_freeze` would refuse every
#: future w1 render — the campaign's own record would become unreadable to make the next one
#: possible. RENAMING the w1 file is the same commit, which is why `w1-ingestion` keeps the exact
#: paths the tag froze, byte-identical `[N4]`.
_BARS_REL: dict[str, str] = {
    "w1-ingestion": "eval/packs/model-validator/bars.toml",
    "w1b-ingestion": "eval/packs/model-validator/bars-w1b-ingestion.toml",
    "w2-retrieval": "eval/packs/model-validator/bars-w2-retrieval.toml",
}
_OVERLAY_REL: dict[str, str] = {
    "w1-ingestion": "eval/packs/model-validator/oi144-scope/aliases-overlay.json",
    "w1b-ingestion": "eval/packs/model-validator/oi144-scope/aliases-overlay-w1b-ingestion.json",
    "w2-retrieval": "eval/packs/model-validator/oi144-scope/aliases-overlay-w2-retrieval.json",
}

#: The committed, NEVER-CANONICAL shape file. `SHIPPED_INERT` is a snapshot of THIS, so the M4
#: placeholder refusal keeps meaning something after a window's file is pinned with real values —
#: before the template existed, pinning w1 turned the three "the shipped file is inert" tests into
#: failures and there was nothing left to compare a new window's file against.
TEMPLATE_BARS_REL = "eval/packs/model-validator/bars-template.toml"

#: The annotated tag that anchors the pin in git. One per serving window, because window 2 gets
#: its own pin block or its own file (`[G-carry]`, PREREG §8).
PIN_TAG_PREFIX = "e6-pin-"

#: The values `bars.toml` SHIPS, keyed ``<section>.<name>`` (a ``[tier2]`` row's ``bound``).
#: Each is inert by construction — a bound nothing can breach, a floor nothing can miss — so a
#: pinned file still carrying one is a bar that was never chosen. `require_pinned` refuses that
#: unless ``[meta].deliberately_inert`` names it.
#:
#: This constant is a SNAPSHOT of the shipped SHAPE, not a read of it: reading a file to decide
#: what that file shipped with would check nothing. It is verified against the committed
#: `bars-template.toml` — and against every UNPINNED file in the window map — by
#: `test_shipped_placeholders_match_the_constant`, so the two cannot drift. It is NOT compared to
#: a pinned file, whose whole point is that its numbers were chosen `[B1]`.
SHIPPED_INERT: dict[str, float] = {
    "scope.emission_recall_floor_high": 0.0,
    # schema-2 `[scope]` placeholders (round 1b). Each is inert in ITS OWN direction: a
    # required reduction of 0.0 is a reduction every arm achieves, a family ceiling of 1e6 is
    # a ceiling nothing can breach, a presence floor of 0.0 is a floor nothing can miss, and
    # an anchor REPORT bound of -1.0 never trips. They are listed here so the M4 refusal
    # covers a schema-2 pin too: a `[scope]` bar left at its shipped value is a bar nobody
    # chose, whichever schema the file is written in.
    "scope.metric_a_bound": 0.0,
    "scope.metric_a_family_bound": 1000000.0,
    "scope.metric_b_bound": 0.0,
    "scope.anchor_delta_report_bound": -1.0,
    "scope.control_leakage_ceiling": 1.0,
    "scope.anchor_delta_regression_bound": -1.0,
    "tier2.extraction_f1": -1.0,
    "tier2.stability_jaccard": 0.0,
    "tier2.resolution": -1.0,
    "tier2.contradiction": -1.0,
    "tier2.realcorpus_floor": -1.0,
    "tier2.ocr_clean_median_cer": 1000000.0,
    "tier2.ocr_empty_output_pages": 1000000.0,
    "tier2.ocr_near_blank_pages": 1000000.0,
    "tier2.throughput_per_stream": 0.0,
    "tier2.throughput_abs_floor": 0.0,
    "tier2.task_language_policy_violations": 1000000.0,
    # W8-1 lane C: the `surge` leg's placeholder. Report-only by owner charter (D-IMPL-278
    # decision 1), so an `abs-max` ceiling of 1e6 over a count is inert by construction. It is
    # NOT renamed at the W8-2 pin — window plan §7b's "renamed here — or left inert" is settled
    # as LEFT INERT (session 86 lane H2, MINOR-7 ii): a diagnostic carries no bar, so the pin
    # names this key in `[meta].deliberately_inert` and leaves the value where it is.
    "tier2.surge_placeholder": 1000000.0,
    # ---- window 2 (`w2-retrieval`), PREREG-e6-w2 §4 `[OPEN-1]`. Every one of them ships INERT
    # and stays inert here: this lane pins NO number (a `-1.0` delta floor every arm clears, a
    # 0.0 abs-min floor nothing can miss, a 1e6 ceiling nothing can breach). Which of them may
    # be GATED at all is `[OPEN-11]`, an owner ruling at the pre-execution review, and each
    # still owes its own construct-validity (c)/(d) — lane B computes those.
    "tier2.task_fact_score": -1.0,
    "tier2.task_provenance_score": -1.0,
    "tier2.provenance_verified_fraction": 0.0,
    "tier2.ttft_p90_ms": 1000000.0,
}

#: The keys `[verdict]` may carry, refused the same way `[meta]`, `[scope]` and a `[tier2]`
#: bound table are `[Y8]`.
#:
#: `[verdict]` was the last section still ignoring unknown keys, and the window-2 block is
#: exactly where that stops being survivable: a mistyped ``tier3_withheld`` reads as FALSE,
#: which SILENTLY PASSES the two tier-3 bars this window cannot yet answer — a typo that
#: loosens a verdict is the one direction a fail-safe reader must not have. (A mistyped
#: ``open7_ruling`` is fail-SAFE — absent means unruled means the `SWAP-PENDING-OWNER`
#: ceiling — but it is refused here too, so neither shape depends on which way the typo fell.)
#:
#: Every window's file loads unchanged: w1, w1b and the template carry the four ingestion keys,
#: and window 2 carries the two below beside the two that still mean something there.
_VERDICT_KEYS = frozenset(
    {
        "swap_requires_scope_rating",
        "swap_with_conditions_max_breached_tier2",
        "tier3_flag_blocks_swap",
        "claim_plane_requires_task_leg",
        "tier3_withheld",
        "open7_ruling",
    }
)

#: The two `[verdict]` keys that are ONE shape: present together (an ingestion window) or absent
#: together (window 2). `load` refuses a file carrying one without the other (r1 MINOR-2).
_PAIRED_INGESTION_VERDICT_KEYS = frozenset(
    {"swap_requires_scope_rating", "claim_plane_requires_task_leg"}
)


class UnknownWindow(KeyError):
    """A ``--window`` value with no bars/overlay path — never silently w1's frozen file."""

    def __init__(self, window: str) -> None:
        super().__init__(
            f"unknown E6 window {window!r}; the pre-registered windows are {list(WINDOWS)}. "
            "A window with no entry in the bars map has no pin, no overlay and no tag, and "
            "defaulting it to w1's frozen file would score a new run against the old pin"
        )


class BarsInvalid(ValueError):
    """`bars.toml` is malformed or self-inconsistent — a typo must never read as a bar."""


class BarsUnpinned(RuntimeError):
    """`[meta].pinned` is false: these bars are still SHAPES, so no verdict may be rendered."""


class GitFreezeBroken(RuntimeError):
    """The pin's git anchor does not hold — the bars moved after the tag, or cannot be read."""


@dataclass(frozen=True)
class CeilingProbe:
    """What a GATED bar's ceiling (or floor) actually IS, and the script that measured it.

    The owner's construct-validity rule (session 70) made "what is this metric's ceiling under
    the arms' real emissions" a question every gated bar answers BEFORE it is pinned — and
    E6 window 1 is the case for making the answer a code refusal rather than prose: the OI-144
    recall floor was pinned at 0.20 against a metric whose structural ceiling on that pack was
    about 0.10, so the bar was unreachable by construction and NO-SWAP was decided by it
    (plan section 2.5 `[M10]`, OI-287).

    ``value`` is on the BOUND'S OWN SCALE, not on the metric's, because that is the only scale
    on which "beyond the probe value" is decidable: a delta bound's probe value is the most
    extreme delta the arms can produce, a floor's is the ceiling the metric can reach, a
    ceiling's is the floor it can reach. `require_pinned` refuses a threshold beyond it and the
    scorecard RE-RUNS ``script`` and re-compares — a probe nobody can reproduce is a claim.

    ``arm``/``utc`` say which logs it was computed from and when: every 1b probe reads the
    INCUMBENT's 1b logs, in the window between its last leg and ``pinned_utc`` (`[W2]`).

    ``script`` is a bare repo-relative file path, and the plan's probe→file map gives ONE
    subcommand to a bar GROUP (metric A's two halves, the two throughput bars, the two
    ``[tier3]`` flags), so a script is shared by two bars more often than not. The scorecard
    therefore invokes it as ``python <script> --run-root <root> --window <w> --arm <arm> --bar
    <label>`` and ``--bar`` — the bar's own label, e.g. ``[scope].metric_a_family_bound`` — is
    the identity a shared script answers for. A probe script that ignores it can only answer
    one of the bars it serves (contract E; `scorecard.ProbeRunner`).

    ``derived_bound`` exists on ONE bar — `METRIC_A_BOUND_LABEL` — and only when the file pins
    the X rule: it is ``s x value``, the product the pinned bound must equal, written by the
    probe that read ``value`` rather than typed beside it (owner ruling S72 #2, PREREG §7.1
    `[OPEN-3]`). It is `None` everywhere else, and a `derived_bound` on any other bar's probe is
    `BarsInvalid`.
    """

    script: str
    value: float
    arm: str
    utc: str
    derived_bound: float | None = None


@dataclass(frozen=True)
class Bound:
    """One ``[tier2]`` bound: the number, how to compare it, its soft zone, and WHAT it reads.

    ``file``/``metric``/``higher_is_better`` are part of the pin (`[M5]`): which JSON key a bar
    is compared on is a bar, and a bar that lives only in code is not pre-registered.
    ``metric_fallbacks`` exists for the one suite whose own scorer falls back
    (``contradiction``: ``per_type_accuracy`` then ``accuracy``); the resolved name is reported
    and must MATCH across arms, or the row is unmeasured.

    ``languages`` is the OCR bounds' language selector `[X3]`. Empty (the default, and what
    every file written before it existed says) means EVERY language, i.e. today's behaviour.
    A non-empty set gates only those languages; the scorecard renders every other language's
    row with ``status = "report"`` — never breach, never condition, never counted by the
    verdict. Without it, pinning ``ocr_clean_median_cer`` gates EN as well as RU, and an EN
    breach at tolerance 0 is NO-SWAP — which is not what "EN report-only" means (decision 5).

    ``ceiling_probe`` is the construct-validity refusal (`CeilingProbe`), required on every
    gated bar of a schema-2 file.
    """

    name: str
    bound: float
    kind: str
    tolerance: float
    file: str
    metric: str
    higher_is_better: bool
    metric_fallbacks: tuple[str, ...] = ()
    window: str = ""
    languages: tuple[str, ...] = ()
    ceiling_probe: CeilingProbe | None = None
    #: REPORT-ONLY: the row is rendered with its numbers and NO verdict word — never a breach,
    #: never a condition, never counted by `scorecard._verdict`, and never a `gated_bars` entry
    #: (owner ruling R8, session 87: window 2's gated set is `answer_language_violations`
    #: alone). It is the ROW-level twin of the `languages` selector, which does the same thing
    #: per language. WHY a marker rather than deleting the row: a report-only reading with no
    #: row at all is invisible, and "a PASS printed on a report-only bar is not a reading"
    #: (OI-386) is about the VERDICT WORD, not about the number.
    report_only: bool = False
    #: Where this row's construct-validity (a)-(d) evidence lives — a repo path, printed on the
    #: scorecard beside the row. REQUIRED on a `report_only` row: the session-70 construct rule
    #: makes "report-only" a finding about the criterion, and a finding with no evidence behind
    #: it is an assertion. A row that is not report-only may still carry it.
    construct_evidence: str = ""

    @property
    def metric_names(self) -> tuple[str, ...]:
        """The metric names to try, most-preferred first."""
        return (self.metric, *self.metric_fallbacks)

    def gates_language(self, language: str) -> bool:
        """True when this bound GATES ``language``; False when the row is report-only `[X3]`."""
        return not self.languages or language in self.languages


@dataclass(frozen=True)
class Meta:
    pinned: bool
    pinned_utc: str
    pinned_commit: str
    baseline_run: str
    overlay_sha256: str
    #: The annotated git tag on the pin commit — the freeze's anchor outside the run root.
    pin_tag: str = ""
    #: sha256 of the incumbent's ``scope/raw.jsonl`` AT THE PIN `[M1]`. The scope exemption
    #: (an incumbent file legitimately re-scored post-pin) is only sound against THIS log; a
    #: ``scope --resume`` after the pin would otherwise buy new model time into the baseline
    #: and still satisfy the old exemption, because the exemption compared the file to itself.
    baseline_scope_raw_sha256: str = ""
    #: Bars knowingly left at their shipped inert value `[M4]`.
    deliberately_inert: tuple[str, ...] = ()
    #: The serving window this file pre-registers, when the file says so (plan section 2.4
    #: `[V1][X6]` writes ``window = "w1b-ingestion"`` into the 1b ``[meta]``). OPTIONAL and
    #: REDUNDANT by design — the window map's key IS the window, and `bars_rel` is what the
    #: code resolves — so window 1's frozen file, which predates the field, stays valid. When
    #: it IS written, `load` refuses a value naming another window's file: a `[meta]` key the
    #: reader silently ignored would be a pin field that exists on one build and not on
    #: another `[Y8]`, and refusing it at load is also why the field has to be KNOWN here at
    #: all (the strict key set turned the plan's own `[meta]` into a `BarsInvalid`).
    window: str = ""
    #: sha256 of each OCR pack's ``sample-manifest.jsonl``, IN PACK ORDER `[Y1]`.
    #:
    #: Pack composition is the largest mover of the gated CER median (plan section 2.7), and
    #: nothing stopped the pack changing between the incumbent's leg and the candidate's: the
    #: w1 ``ocr.json`` records pack PATH LABELS, which are equal whatever the directory holds.
    #: So the pack joins the pin here, exactly as ``overlay_sha256`` does, and the scorecard
    #: WITHHOLDS the OCR rows when either arm's recorded shas differ from these or from each
    #: other. Window 1's file has none and stays valid — the rule is schema-2 only `[Y4]`.
    ocr_pack_sha256: tuple[str, ...] = ()


@dataclass(frozen=True)
class Bars:
    path: Path
    sha256: str
    meta: Meta
    scope: dict[str, Any]
    tier1: dict[str, Any]
    tier2: dict[str, Bound]
    tier3: dict[str, Any]
    verdict: dict[str, Any]
    #: The bare scalars `[tier2]` carries beside its bound tables (`TIER2_SCALARS`).
    tier2_scalars: dict[str, float] = field(default_factory=dict)
    #: The ``[soak]`` section (`SOAK_KEYS`), as loaded. EMPTY on every window whose soak load
    #: lives in `soak.WINDOW_LOAD` — the section is not a bar and carries no pin of its own;
    #: it is where a window with no module constant (`SOAK_SECTION_WINDOWS`) pre-registers the
    #: `SOAK_KEYS` the soak's door reads. `load` refuses an unknown key or an unusable value;
    #: `soak_missing` names what is still unruled, and `require_pinned` refuses a pinned file
    #: of such a window that is missing any of them.
    soak: dict[str, float] = field(default_factory=dict)
    #: The raw TOML, kept so the scorecard can record exactly what it read.
    raw: dict[str, Any] = field(default_factory=dict)
    #: Pin-chain refusals this file did NOT have to answer, each with the reason it did not
    #: apply (`require_pinned`, session 88 lane T4 / OI-416 family). EMPTY on every window that
    #: takes the scope probe and carries a real throughput bar — i.e. on both PINNED ingestion
    #: windows. A skip nobody can see is a refusal quietly deleted, so the scorecard PRINTS
    #: this list and the run log carries it.
    skipped_refusals: tuple[str, ...] = ()

    # -- typed accessors for the keys the scorecard gates on; a missing key is a defect in
    # -- bars.toml, not a default to be invented at the sitting, so these raise.
    @property
    def scope_schema(self) -> int:
        """The ``[scope]`` schema version — 1 when the file does not say (every w1-era file)."""
        raw = self.scope.get("schema")
        return 1 if raw is None else int(raw)

    def scope_value(self, key: str) -> Any:
        return _require(self.scope, key, "[scope]", self.path)

    def _section_probe(self, section: str, table: dict[str, Any], key: str) -> CeilingProbe | None:
        """The ``[<section>.ceiling_probe.<key>]`` sub-table of a gated bar, if present.

        One reader for ``[scope]`` and ``[tier3]`` both: they are the two sections whose gated
        bars are BARE SCALARS, so a probe has nowhere to live inside the bar itself.
        """
        probes = table.get(_SCOPE_PROBES)
        if not isinstance(probes, dict):
            return None
        body = probes.get(key)
        if not isinstance(body, dict):
            return None
        return _probe(
            f"[{section}.{_SCOPE_PROBES}].{key}",
            body,
            self.path,
            allow_derived_bound=(section == "scope" and key == METRIC_A_BOUND_KEY),
        )

    def metric_a_bound_rule(self) -> MetricABoundRule | None:
        """The pinned X RULE, or `None` when this file pins a fixed level instead.

        Re-parsed on each call rather than stored on the dataclass: `load` has already REFUSED
        a malformed rule, so this cannot raise on a file that loaded, and keeping `[scope]` the
        single source means a `dataclasses.replace` of ``scope`` (which several tests and
        `ceiling_probe` do) can never leave the rule and the section disagreeing.
        """
        return _metric_a_bound_rule(self.scope, self.path)

    def scope_probe(self, key: str) -> CeilingProbe | None:
        """The ``[scope.ceiling_probe.<key>]`` sub-table of a schema-2 gated bar, if present."""
        return self._section_probe("scope", self.scope, key)

    def tier3_probe(self, key: str) -> CeilingProbe | None:
        """The ``[tier3.ceiling_probe.<key>]`` sub-table of a gated flag bar, if present."""
        return self._section_probe("tier3", self.tier3, key)

    def tier1_value(self, key: str) -> float:
        return float(_require(self.tier1, key, "[tier1]", self.path))

    def tier3_value(self, key: str) -> float:
        return float(_require(self.tier3, key, "[tier3]", self.path))

    def verdict_value(self, key: str) -> Any:
        return _require(self.verdict, key, "[verdict]", self.path)


def _require(table: dict[str, Any], key: str, label: str, path: Path) -> Any:
    if key not in table:
        raise BarsInvalid(f"{path}: {label} is missing the required key {key!r}")
    return table[key]


def _probe(label: str, body: Any, path: Path, *, allow_derived_bound: bool = False) -> CeilingProbe:
    """Parse one ``ceiling_probe`` sub-table. Unknown or missing keys are `BarsInvalid`.

    ``allow_derived_bound`` is True for `METRIC_A_BOUND_LABEL`'s probe alone (owner ruling S72
    #2): that bar's pinned value is ``s x value`` under the X rule, and the product travels with
    the reading it was taken from. On every other bar the key stays unknown.
    """
    known = _PROBE_KEYS | ({DERIVED_BOUND_KEY} if allow_derived_bound else frozenset())
    if not isinstance(body, dict):
        raise BarsInvalid(
            f"{path}: {label}.ceiling_probe must be a table "
            f"{{script, value, arm, utc}}, got {type(body).__name__}"
        )
    missing = sorted(_PROBE_KEYS - set(body))
    if missing:
        raise BarsInvalid(f"{path}: {label}.ceiling_probe is missing {missing}")
    unknown = sorted(set(body) - known)
    if unknown:
        raise BarsInvalid(
            f"{path}: {label}.ceiling_probe carries unknown key(s) {unknown}; a probe is "
            f"{sorted(known)} and nothing else"
        )
    value = body["value"]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise BarsInvalid(f"{path}: {label}.ceiling_probe.value must be a number, got {value!r}")
    derived = body.get(DERIVED_BOUND_KEY)
    if derived is not None and (isinstance(derived, bool) or not isinstance(derived, int | float)):
        raise BarsInvalid(
            f"{path}: {label}.ceiling_probe.{DERIVED_BOUND_KEY} must be a number, got {derived!r}"
        )
    return CeilingProbe(
        script=str(body["script"]),
        value=float(value),
        arm=str(body["arm"]),
        utc=str(body["utc"]),
        derived_bound=None if derived is None else float(derived),
    )


def _bound(name: str, body: Any, path: Path) -> Bound:
    if not isinstance(body, dict):
        raise BarsInvalid(
            f"{path}: [tier2].{name} must be a table {{bound, kind, tolerance, file, metric, "
            f"higher_is_better}}, got {type(body).__name__}"
        )
    required = ("bound", "kind", "tolerance", "file", "metric", "higher_is_better")
    missing = [k for k in required if k not in body]
    if missing:
        raise BarsInvalid(f"{path}: [tier2].{name} is missing {missing}")
    # `[Y8]`: an unknown key used to be IGNORED, which turns a typo and a version skew into the
    # same silent bar move — `language = ["ru"]` (or `languages` read by a build that predates
    # the field) gates every language while the file's sha still says it was pre-registered.
    unknown = sorted(set(body) - _BOUND_KEYS)
    if unknown:
        raise BarsInvalid(
            f"{path}: [tier2].{name} carries unknown key(s) {unknown}; a bound is "
            f"{sorted(_BOUND_KEYS)} and nothing else — an ignored key is a bar that reads "
            "differently on two builds of the reader while the pin's sha says it did not move"
        )
    kind = str(body["kind"])
    if kind not in BOUND_KINDS:
        raise BarsInvalid(
            f"{path}: [tier2].{name}.kind is {kind!r}; known kinds are {list(BOUND_KINDS)}"
        )
    tolerance = float(body["tolerance"])
    if tolerance < 0:
        raise BarsInvalid(f"{path}: [tier2].{name}.tolerance is negative ({tolerance})")
    if kind in _ZERO_TOLERANCE_KINDS and tolerance != 0:
        raise BarsInvalid(
            f"{path}: [tier2].{name} is {kind} with tolerance {tolerance} — an absolute "
            "floor/ceiling has no soft zone (a tolerated breach of it is just a different bound)"
        )
    if not isinstance(body["higher_is_better"], bool):
        raise BarsInvalid(
            f"{path}: [tier2].{name}.higher_is_better must be a boolean, got "
            f"{body['higher_is_better']!r} — the direction of a bar is not a truthy value"
        )
    fallbacks = body.get("metric_fallbacks") or []
    if not isinstance(fallbacks, list):
        raise BarsInvalid(f"{path}: [tier2].{name}.metric_fallbacks must be a list")
    languages = body.get("languages") or []
    if not isinstance(languages, list) or any(not isinstance(x, str) for x in languages):
        raise BarsInvalid(
            f"{path}: [tier2].{name}.languages must be a list of language codes "
            '(e.g. ["ru"]); an empty list or an absent key means EVERY language'
        )
    report_only = body.get("report_only", False)
    if not isinstance(report_only, bool):
        raise BarsInvalid(
            f"{path}: [tier2].{name}.report_only must be a boolean, got {report_only!r} — "
            "whether a row reaches the verdict is not a truthy value"
        )
    evidence = body.get("construct_evidence", "")
    if not isinstance(evidence, str):
        raise BarsInvalid(
            f"{path}: [tier2].{name}.construct_evidence must be a string path, got {evidence!r}"
        )
    if report_only and not evidence.strip():
        raise BarsInvalid(
            f"{path}: [tier2].{name} is report_only with no construct_evidence. Report-only is "
            "a FINDING about the criterion (session-70 construct rule: what moves the reading, "
            "what else moves it, its real ceiling, and whether it separates a known-better "
            "case) — a finding with nothing behind it is an assertion, and the row's reader "
            "has no way to check it"
        )
    probe_body = body.get("ceiling_probe")
    probe = None if probe_body is None else _probe(f"[tier2].{name}", probe_body, path)
    return Bound(
        name=name,
        bound=float(body["bound"]),
        kind=kind,
        tolerance=tolerance,
        file=str(body["file"]),
        metric=str(body["metric"]),
        higher_is_better=bool(body["higher_is_better"]),
        metric_fallbacks=tuple(str(f) for f in fallbacks),
        window=str(body.get("window") or ""),
        languages=tuple(str(x) for x in languages),
        ceiling_probe=probe,
        report_only=report_only,
        construct_evidence=evidence.strip(),
    )


def sha256(path: Path | str) -> str:
    """sha256 of the bars file — the value frozen into the first candidate's arm record."""
    return sha256_file(path)


def load(path: Path | str) -> Bars:
    """Parse and validate `bars.toml`. Raises `BarsInvalid`; does NOT check the pin."""
    p = Path(path)
    if not p.exists():
        raise BarsInvalid(f"{p} does not exist")
    with p.open("rb") as fh:
        raw = tomllib.load(fh)
    meta_raw = dict(raw.get("meta") or {})
    unknown_meta = sorted(set(meta_raw) - _META_KEYS)
    if unknown_meta:
        raise BarsInvalid(
            f"{p}: [meta] carries unknown key(s) {unknown_meta}; the pin's fields are "
            f"{sorted(_META_KEYS)}. A key this reader ignores is a pin field that exists on "
            "one build and not on another `[Y8]`"
        )
    declared_window = meta_raw.get("window")
    if declared_window is not None:
        # The plan's own 1b `[meta]` is window-scoped (`window = "w1b-ingestion"`), so the
        # strict key set above has to KNOW the field or the first pin written to the plan's
        # wording is a `BarsInvalid`. Knowing it means checking it: a file that NAMES a window
        # other than the one whose canonical file it is would be a pin pointing at someone
        # else's bars. Compared on the canonical FILE NAME, not the full path, so a test or a
        # review copy of the file still loads.
        if not isinstance(declared_window, str) or declared_window not in _BARS_REL:
            raise BarsInvalid(
                f"{p}: [meta].window is {declared_window!r}; the windows this reader knows are "
                f"{sorted(_BARS_REL)}"
            )
        expected = Path(_BARS_REL[declared_window]).name
        if p.name != expected:
            raise BarsInvalid(
                f"{p}: [meta].window says {declared_window!r}, whose canonical bars file is "
                f"{expected!r} — this file is {p.name!r}. The window map's key IS the window; "
                "a [meta].window naming another window's file is a pin pointing at bars nobody "
                "reads here"
            )
    scope_raw = dict(raw.get("scope") or {})
    unknown_scope = sorted(set(scope_raw) - _SCOPE_KEYS)
    if unknown_scope:
        raise BarsInvalid(
            f"{p}: [scope] carries unknown key(s) {unknown_scope}; the keys this reader knows "
            f"are {sorted(_SCOPE_KEYS)}. A `[scope]` bar is a BARE SCALAR, so a typo is a row "
            "nobody gates on and a bar that silently went missing `[Y8]`"
        )
    # The X rule's SHAPE is checked at load, where every other key's is: a rule the reader
    # cannot parse is a mechanism that silently is not there (owner ruling S72 #2).
    _metric_a_bound_rule(scope_raw, p)
    schema = scope_raw.get("schema", 1)
    if isinstance(schema, bool) or not isinstance(schema, int) or schema not in SCOPE_SCHEMAS:
        raise BarsInvalid(
            f"{p}: [scope].schema is {schema!r}; the schemas this reader understands are "
            f"{list(SCOPE_SCHEMAS)} (absent = 1, the window-1 rating)"
        )
    if schema != 2 and METRIC_A_BOUND_RULE_KEY in scope_raw:
        # Fable round 1, m1: `_SCOPE_KEYS` is shared by both schemas, so without this a
        # schema-1 `[scope]` could carry the rule and mean nothing by it — the very `[Y8]`
        # class ("a key this reader accepts and no reader acts on") the section otherwise
        # refuses. Metric A does not exist in the schema-1 rating, so neither can its rule.
        raise BarsInvalid(
            f"{p}: [scope] is schema {schema} but carries {METRIC_A_BOUND_RULE_KEY!r}; the X "
            "rule is metric A's, and metric A is a schema-2 reading — on a schema-1 file the "
            "key is a pre-registration nothing applies"
        )
    verdict_raw = dict(raw.get("verdict") or {})
    unknown_verdict = sorted(set(verdict_raw) - _VERDICT_KEYS)
    if unknown_verdict:
        raise BarsInvalid(
            f"{p}: [verdict] carries unknown key(s) {unknown_verdict}; the keys this reader "
            f"knows are {sorted(_VERDICT_KEYS)}. A verdict rule this reader does not act on is "
            "a rule that is not there — and a mistyped `tier3_withheld` reads FALSE, which "
            "silently PASSES the bars it was written to withhold `[Y8]`"
        )
    # The two INGESTION keys travel together, both present or both absent (r1 MINOR-2). They
    # describe ONE shape: a window that gates on the scope rating is a window whose extraction
    # candidate is also a claim-plane candidate, and window 2 pre-registers the absence of both.
    # A file carrying one without the other is a THIRD shape nobody pre-registered — and the
    # readers of each absence default in OPPOSITE directions (no rating gate; no SWAP-PENDING-W2
    # pend), so a half-shape quietly loosens whichever half was forgotten.
    present = sorted(_PAIRED_INGESTION_VERDICT_KEYS & set(verdict_raw))
    if present and len(present) != len(_PAIRED_INGESTION_VERDICT_KEYS):
        missing = sorted(_PAIRED_INGESTION_VERDICT_KEYS - set(verdict_raw))
        raise BarsInvalid(
            f"{p}: [verdict] carries {present} but not {missing}. Those keys are ONE "
            "pre-registered shape — an ingestion window gates on the scope rating AND pends on "
            "the window-2 task leg; window 2 omits BOTH (PREREG-e6-w2 §4.6). Carrying one alone "
            "is a shape no pre-registration describes, and the reader of the missing half would "
            "default in the loosening direction"
        )
    packs = meta_raw.get("ocr_pack_sha256") or []
    if not isinstance(packs, list) or any(not isinstance(x, str) for x in packs):
        raise BarsInvalid(
            f"{p}: [meta].ocr_pack_sha256 must be a list of sha256 strings in PACK ORDER"
        )
    tier2_all = dict(raw.get("tier2") or {})
    scalars: dict[str, float] = {}
    for key in TIER2_SCALARS:
        if key not in tier2_all:
            continue
        value = tier2_all.pop(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise BarsInvalid(f"{p}: [tier2].{key} must be a number, got {value!r}")
        scalars[key] = float(value)
    tier2_raw = tier2_all
    if not tier2_raw:
        raise BarsInvalid(
            f"{p}: [tier2] is empty — a validator with no regression bound is not one"
        )
    soak_raw = dict(raw.get("soak") or {})
    unknown_soak = sorted(set(soak_raw) - _SOAK_KEYS)
    if unknown_soak:
        raise BarsInvalid(
            f"{p}: [soak] carries unknown key(s) {unknown_soak}; the keys this reader knows are "
            f"{list(SOAK_KEYS)}. The soak's door reads exactly those, so any other key is "
            "a load parameter nobody applies `[Y8]`"
        )
    soak_values: dict[str, float] = {}
    for key, value in sorted(soak_raw.items()):
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise BarsInvalid(
                f"{p}: [soak].{key} is {value!r}, not a number — an unread load parameter is "
                "not a pre-registered one"
            )
        if not math.isfinite(float(value)) or float(value) <= 0:
            raise BarsInvalid(
                f"{p}: [soak].{key} is {value!r}; every soak load parameter must be a positive "
                "finite number (a width of 0 is no load, and a floor of 0 is no floor)"
            )
        if key in _SOAK_FRACTION_KEYS and float(value) > 1.0:
            raise BarsInvalid(
                f"{p}: [soak].{key} is {value!r}; it is a FRACTION of the request tally and "
                "must be <= 1 (a share of the requests, never a count of them)"
            )
        soak_values[key] = float(value)
    inert = meta_raw.get("deliberately_inert") or []
    if not isinstance(inert, list):
        raise BarsInvalid(f"{p}: [meta].deliberately_inert must be a list of 'section.name' keys")
    bounds = {name: _bound(name, body, p) for name, body in sorted(tier2_raw.items())}
    floor = bounds.get(_ABS_FLOOR_BOUND)
    # Audit row 43, the LOAD half. An INERT floor is not a decode floor — it is a bound nothing
    # can breach, named as such by a written act of the pin — so the scalar beside it is not a
    # second reader of the same number and the two cannot "disagree". Scoped by the inert
    # NAMING, never by the window: a file that really pins a floor is held to the rule.
    load_skipped: list[str] = []
    floor_inert = f"tier2.{_ABS_FLOOR_BOUND}" in {str(k) for k in inert} and (
        floor is not None and float(floor.bound) == SHIPPED_INERT[f"tier2.{_ABS_FLOOR_BOUND}"]
    )
    if floor_inert and floor is not None and "min_decode_tps" in scalars:
        load_skipped.append(
            f"[tier2].min_decode_tps == [tier2].{_ABS_FLOOR_BOUND}.bound: the bound is named "
            "in [meta].deliberately_inert, so it is not a decode floor a second reader reads"
        )
    if (
        not floor_inert
        and "min_decode_tps" in scalars
        and floor is not None
        and scalars["min_decode_tps"] != floor.bound
    ):
        raise BarsInvalid(
            f"{p}: [tier2].min_decode_tps is {scalars['min_decode_tps']} but "
            f"[tier2].{_ABS_FLOOR_BOUND}.bound is {floor.bound}. They are ONE decode floor read "
            "by two readers — the throughput leg while it runs and the scorecard afterwards — so "
            "a difference means the leg can pass a floor the scorecard then fails"
        )
    return Bars(
        path=p,
        sha256=sha256(p),
        meta=Meta(
            window=str(declared_window or ""),
            pinned=bool(meta_raw.get("pinned")),
            pinned_utc=str(meta_raw.get("pinned_utc") or ""),
            pinned_commit=str(meta_raw.get("pinned_commit") or ""),
            baseline_run=str(meta_raw.get("baseline_run") or ""),
            overlay_sha256=str(meta_raw.get("overlay_sha256") or ""),
            pin_tag=str(meta_raw.get("pin_tag") or ""),
            baseline_scope_raw_sha256=str(meta_raw.get("baseline_scope_raw_sha256") or ""),
            deliberately_inert=tuple(str(k) for k in inert),
            ocr_pack_sha256=tuple(str(x) for x in packs),
        ),
        scope=scope_raw,
        tier1=dict(raw.get("tier1") or {}),
        tier2=bounds,
        tier3=dict(raw.get("tier3") or {}),
        verdict=verdict_raw,
        tier2_scalars=scalars,
        soak=soak_values,
        raw=raw,
        skipped_refusals=tuple(load_skipped),
    )


def soak_section(bars: Bars) -> dict[str, float]:
    """The ``[soak]`` load parameters this file pre-registers (`SOAK_KEYS`), as loaded.

    A plain accessor rather than a computed one: `load` has already refused an unknown key and
    an unusable value, so what is here is either a ruled number or absent.
    """
    return dict(bars.soak)


def soak_missing(bars: Bars) -> list[str]:
    """The `SOAK_KEYS` this file does NOT pre-register, in `SOAK_KEYS` order.

    TOML has no null, so "absent" and "unruled" are one state and this is the whole test. The
    soak refuses on the returned list by name (owner act 13 names exactly these keys), and
    `require_pinned` refuses a pinned `SOAK_SECTION_WINDOWS` file for which it is non-empty.
    """
    return [k for k in SOAK_KEYS if k not in bars.soak]


def window_of(bars: Bars) -> str:
    """Which WINDOW this file is, or ``""`` when it is neither canonical nor self-declaring.

    ``[meta].window`` first, because that is the pin's own statement and `load` has already
    refused one that names another window's file. Falling back to the canonical FILE NAME (not
    the full path, so a test or review copy still resolves) is what keeps window 1's frozen
    ``bars.toml`` — which predates the `[meta]` field entirely — a known window rather than an
    anonymous one.
    """
    if bars.meta.window:
        return bars.meta.window
    for window, rel in _BARS_REL.items():
        if bars.path.name == Path(rel).name:
            return window
    return ""


def inert_bounds(bars: Bars) -> list[str]:
    """The ``<section>.<name>`` keys still holding their SHIPPED inert value `[M4]`."""
    still: list[str] = []
    for key, shipped in sorted(SHIPPED_INERT.items()):
        section, _, name = key.partition(".")
        if section == "tier2":
            bound = bars.tier2.get(name)
            value = None if bound is None else bound.bound
        else:
            table = getattr(bars, section, None)
            value = (table or {}).get(name) if isinstance(table, dict) else None
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        if float(value) == float(shipped):
            still.append(key)
    return still


#: OCR bounds are named by prefix in one place, so "does this window run an OCR leg" is one
#: question with one answer (`require_pinned`'s pack-sha rule and the scorecard's row withhold).
_OCR_BOUND_PREFIX = "ocr_"


@dataclass(frozen=True)
class GatedBar:
    """One bar a pinned file GATES on, with the scale its `CeilingProbe` must be read on.

    ``stricter_is_higher`` is derived from the bound's KIND, not from its ``higher_is_better``:
    the probe's ``value`` is on the BOUND's scale, and on that scale ``abs-delta`` is a FLOOR on
    the benefit-signed delta whichever way its metric points. Reading the metric's direction
    here would refuse ``ocr_clean_median_cer`` (a delta floor of -0.005 on a lower-is-better
    metric) against a probe measuring the most extreme achievable delta — a bar the plan pins
    (section 2.2 `[W7]`) rejected by a sign.
    """

    label: str
    bound: float
    stricter_is_higher: bool
    probe: CeilingProbe | None


def window_takes_scope_probe(bars: Bars) -> bool:
    """Does THIS window run the OI-144 scope probe at all? (OI-416 family, lane T4.)

    Read off the ONE pre-registered carrier — ``[verdict].swap_requires_scope_rating``, the key
    that CONSUMES the rating. A window that gates on the rating has the probe; a window that
    pre-registers its absence (window 2, PREREG-e6-w2 §4.6 — the probe and its HIGH/MODERATE
    rating are ingestion constructs and the extract engines are not served there) does not.
    Derived from `[verdict]` rather than from the window NAME so the answer stays a property of
    the pin, not of a string in the code.

    ONE definition, here rather than in the scorecard, because the pin chain and the render now
    both ask it: `require_pinned` scopes the two `[scope]`-derived refusals by it, and
    `scorecard._window_has_scope_probe` is this function.
    """
    return "swap_requires_scope_rating" in bars.verdict


def _stricter_is_higher(kind: str) -> bool:
    """True when a BIGGER number is the stricter bar of ``kind`` (see `GatedBar`)."""
    return kind in ("abs-min", "ratio-min", "abs-delta")


def gated_bars(bars: Bars) -> list[GatedBar]:
    """Every bar of ``bars`` that GATES in this window — what `ceiling_probe` is required on.

    Excluded, and why each exclusion is not a hole:

    * a bound named in ``[meta].deliberately_inert`` — an inert bar gates nothing (it is a
      bound nothing can breach), and `require_pinned`'s M4 rule already makes leaving one a
      written act;
    * a bound declared for ANOTHER window (``window = "w2-retrieval"``) — the leg that answers
      it does not run here, and the scorecard renders it unmeasured for that reason;
    * every schema-1 ``[scope]`` and ``[tier3]`` term — window 1 is pinned and frozen, and the
      construct-validity refusal is a schema-2 rule (plan section 2.5, `[Y4]`).

    INCLUDED, and why it is not optional: the ``[tier3]`` flag bars (`TIER3_GATED`). They are
    scalars, not bound tables, so they were easy to miss — but ``tier3_flag_blocks_swap``
    makes either of them a NO-SWAP on its own, which is exactly the bar shape the OI-287
    refusal exists for.
    """
    inert = set(bars.meta.deliberately_inert)
    out: list[GatedBar] = []
    if bars.scope_schema == 2:
        for key, stricter_high in SCHEMA2_SCOPE_GATED:
            if f"scope.{key}" in inert or key not in bars.scope:
                continue
            value = bars.scope.get(key)
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            out.append(
                GatedBar(
                    label=f"[scope].{key}",
                    bound=float(value),
                    stricter_is_higher=stricter_high,
                    probe=bars.scope_probe(key),
                )
            )
    for name, bound in sorted(bars.tier2.items()):
        # `report_only` joins the exclusions for exactly the reason the other two are here: a
        # row that can never be a breach or a condition gates nothing, so requiring a
        # construct-validity ceiling probe on it would be asking for the ceiling of a number
        # no verdict reads. Its OWN construct evidence is `construct_evidence`, which `_bound`
        # refuses to let it omit (owner ruling R8, session 87).
        if f"tier2.{name}" in inert or bound.window or bound.report_only:
            continue
        out.append(
            GatedBar(
                label=f"[tier2].{name}",
                bound=bound.bound,
                stricter_is_higher=_stricter_is_higher(bound.kind),
                probe=bound.ceiling_probe,
            )
        )
    if bars.scope_schema == 2:
        for key, stricter_high in TIER3_GATED:
            if f"tier3.{key}" in inert or key not in bars.tier3:
                continue
            value = bars.tier3.get(key)
            if isinstance(value, bool) or not isinstance(value, int | float):
                continue
            out.append(
                GatedBar(
                    label=f"[tier3].{key}",
                    bound=float(value),
                    stricter_is_higher=stricter_high,
                    probe=bars.tier3_probe(key),
                )
            )
    return out


#: The windows whose records PREDATE round 1b's three reader refusals (plan section 2.6
#: `[Y4]`). Window 1's arms recorded no ``soak.json``, no ``/version`` in ``tier0.json`` and no
#: pack sha in ``ocr.json``; WITHHELD precedes every other verdict term, so applying the rules
#: there would make every future re-render of the frozen w1 record read WITHHELD.
LEGACY_READER_WINDOWS: tuple[str, ...] = ("w1-ingestion",)


def reader_rules_apply(window: str, bars: Bars) -> bool:
    """Do round 1b's three NEW reader refusals apply to this reading? `[Y4]`

    The plan names the WINDOW MAP as the carrier of the distinction ("schema-2 / non-
    ``w1-ingestion`` windows ONLY"), not the schema alone — and the difference is not academic:
    ``bars-w2-retrieval.toml`` is schema 1, so a schema-only test would exempt window 2 from
    the build-equality, soak and pack-sha rules and let a serving-build confound pass silently
    on w2's throughput rows. Only the frozen legacy windows are exempt; a new window is subject
    to the rules whichever ``[scope]`` schema its file is written in.

    (a) What moves it: the window being read, and the file's ``[scope].schema``. (b) What else:
    nothing — it reads no run artefact. (c) Its range is the two booleans; False for exactly
    the schema-1 legacy windows.
    """
    return bars.scope_schema == 2 or window not in LEGACY_READER_WINDOWS


def _probe_refusals(bars: Bars) -> list[str]:
    """The construct-validity refusals of a schema-2 pin (plan section 2.5 `[M10]`).

    Two of them, and the second is the one window 1 needed: a gated bar with NO probe (nobody
    asked what its ceiling was), and a threshold BEYOND the probe's value — the w1 recall floor
    pinned at 0.20 against a key-blind ceiling of 0.07, which no candidate could ever meet.
    """
    problems: list[str] = []
    for bar in gated_bars(bars):
        if bar.probe is None:
            problems.append(
                f"{bar.label} gates but carries no ceiling_probe — plan section 2.5 requires "
                "{script, value, arm, utc} on every gated bar of a schema-2 file, so the "
                "question 'what is this bar's ceiling under the arms' real emissions' is "
                "answered by a committed script before the pin, not at the sitting"
            )
            continue
        beyond = (
            bar.bound > bar.probe.value if bar.stricter_is_higher else bar.bound < bar.probe.value
        )
        if beyond:
            problems.append(
                f"{bar.label} is pinned at {bar.bound:g}, BEYOND its ceiling_probe value "
                f"{bar.probe.value:g} ({bar.probe.script}, arm {bar.probe.arm}, "
                f"{bar.probe.utc}) — a bar no arm can reach is a verdict decided by the "
                "harness, not by the models (OI-287)"
            )
    return problems


def is_inert(bars: Bars, key: str) -> bool:
    """Is ``<section>.<name>`` BOTH named in ``deliberately_inert`` AND at its shipped value?

    THE one-line definition of "inert", read by every consumer (round 1, MAJOR-1): the pin-chain
    refusals here and `scorecard._inert_or_foreign_row`'s render. Both halves are required,
    because each alone is the failure the other catches — an inert VALUE nobody named is a bar
    chosen by forgetting it (the `leftover` rule), and a NAME over a chosen value is a kill
    switch (the `named_live` rule). `require_pinned` refuses both, so on a pinned file the two
    halves always agree; this stays honest on an UNPINNED one too, which is what the scorecard
    renders during a dry run.
    """
    return key in set(bars.meta.deliberately_inert) and key in set(inert_bounds(bars))


def is_report_only(bars: Bars, key: str) -> bool:
    """Is ``<section>.<name>`` a `[tier2]` row marked ``report_only`` (owner ruling R8)?

    The KEY-level spelling of the one predicate every other reader already uses: `gated_bars`
    and `scorecard._tier2` hold the `Bound` and branch on ``bound.report_only`` directly; the
    pin chain holds only the ``<section>.<name>`` key, so it asks the same question here rather
    than growing a second notion of report-only that could drift from the render's.

    Only `[tier2]` rows carry the marker — a `[scope]` or `[tier3]` scalar is a bare number with
    no row to mark — so every other section answers False, and so does an absent row.
    """
    section, _, name = key.partition(".")
    if section != "tier2":
        return False
    bound = bars.tier2.get(name)
    return bound is not None and bound.report_only


def _floor_is_inert(bars: Bars) -> bool:
    """Audit row 43: is the throughput floor inert?

    A bound nothing can breach, left there as a written act of the pin, is not a decode floor —
    and its scalar twin is then not a second reader of one number.
    """
    return is_inert(bars, f"tier2.{_ABS_FLOOR_BOUND}")


def _with_skips(bars: Bars, skipped: list[str]) -> Bars:
    """``bars`` carrying ``skipped``, or ``bars`` ITSELF when nothing was skipped.

    The identity is deliberate: every window that skips nothing — both PINNED ingestion
    windows, and the shape files — gets back the very object it passed in, so no caller can
    tell that `require_pinned` ever learned to return a different one.
    """
    if tuple(skipped) == bars.skipped_refusals:
        return bars
    return replace(bars, skipped_refusals=tuple(skipped))


def require_pinned(bars: Bars) -> Bars:
    """Return ``bars`` if `[meta].pinned`; otherwise raise `BarsUnpinned` naming what is missing.

    A pin is not just the flag. An unset ``pinned_utc`` makes the incumbent stamp rule (F3)
    unenforceable; an unset ``baseline_run`` makes "which baseline" a matter of memory; an unset
    ``pin_tag`` or ``pinned_commit`` leaves the freeze with no anchor outside the run root
    (Fable B1); an unset ``baseline_scope_raw_sha256`` lets post-pin model time into the
    baseline through the scope exemption (`[M1]`). All of them are part of what ``pinned = true``
    asserts, so all of them are checked here.

    Two further refusals are about the CONTENT of the pin rather than its completeness:

    * a bar still holding its shipped inert value and not named in ``deliberately_inert``
      (`[M4]`) — the inert value is what an UNPINNED file says, and a pin must not be able to
      inherit it silently;
    * ``emission_recall_floor_high <= 0`` (`[M9]`) — ``symmetry_all_labels`` counts a replicate
      pair as agreeing when BOTH replicates emitted nothing, so a model that says nothing scores
      a perfect symmetry. The recall floor is the ONLY thing that makes that impossible, and a
      floor of zero silently removes it. The two bars are one mechanism, not two. **Schema 1
      only** (`[V4][W1]`): schema 2 withdraws ``emission_recall`` as a gate — its ceiling on
      the OI-144 pack is about 0.1 against a pinned floor of 0.20 (OI-287) — so the same rule
      applied there would demand the very bar the round removed.

    A schema-2 pin is checked on four further things, each replacing a schema-1 mechanism it
    retired (plan sections 2.4/2.5/2.6):

    * the ``[scope]`` key set is COMPLETE — a missing key would surface as a `BarsInvalid`
      while rendering the sitting's scorecard instead of at the pin, which is the wrong end;
    * the SILENCE mechanism: a ``realcorpus_floor`` tier-2 bound, present and finite. Neither
      metric A nor metric B penalises a model that says nothing (fewer claims mean fewer
      collision groups; consistently emitting only easy facts scores presence 1.0), so the
      silver-fact floor recall is the only term that does — and an absent or infinite bound
      removes it as silently as a zero recall floor did;
    * ``[meta].ocr_pack_sha256``, when the file carries an OCR bound: pack composition is the
      largest mover of the gated CER median, and a pack that changed between the arms is not a
      comparison. A window with no OCR bound has no pack to pin and is not asked for one;
    * every GATED bar carries a `CeilingProbe` and is not pinned beyond it (`_probe_refusals`).

    One refusal is scoped by WINDOW rather than by schema, and is therefore checked BEFORE the
    schema-1 return above: a window in `RULE_REQUIRED_WINDOWS` must pin the metric-A X RULE
    (owner ruling S72 #2). **Pinning the rule implies schema 2** — metric A exists nowhere else,
    and `load` refuses the key on a schema-1 file — so the refusal covers both a schema-2 pin
    with the rule deleted and a schema-1 body wearing that window's name (round 4, M1).
    """
    if not bars.meta.pinned:
        raise BarsUnpinned(
            f"{bars.path} has [meta].pinned = false — the bars are still SHAPES. Pin them at the "
            "D-IMPL-183 pre-execution review, after the incumbent baseline exists and before any "
            "candidate arm-register."
        )
    skipped: list[str] = list(bars.skipped_refusals)
    takes_probe = window_takes_scope_probe(bars)
    required_meta = [
        "pinned_utc",
        "pinned_commit",
        "baseline_run",
        "overlay_sha256",
        "pin_tag",
        "baseline_scope_raw_sha256",
    ]
    if not takes_probe:
        # OI-416 family (audit row 41). `baseline_scope_raw_sha256` pins the sha of the
        # INCUMBENT's `scope/raw.jsonl`, and exists for exactly one purpose: the post-pin scope
        # re-score exemption is scoped to THAT log, so new model time cannot enter the baseline
        # through it. A window with no scope probe has no such log and no such exemption, so
        # the only way to satisfy the check is to invent a sentinel — a blank checked by
        # writing "0"*64, which asserts nothing about anything.
        required_meta.remove("baseline_scope_raw_sha256")
        skipped.append(
            "[meta].baseline_scope_raw_sha256 (non-blank): this window does not run the OI-144 "
            "scope probe ([verdict].swap_requires_scope_rating is absent), so it has no "
            "scope/raw.jsonl to pin and no post-pin re-score exemption to scope"
        )
    blank = [k for k in required_meta if not getattr(bars.meta, k).strip()]
    if blank:
        raise BarsUnpinned(
            f"{bars.path} says pinned = true but [meta] {blank} are blank — a pin without them "
            "cannot be enforced (pinned_utc gates the incumbent stamps, baseline_run names the "
            "baseline, overlay_sha256 names the scorer overlay, pin_tag + pinned_commit anchor "
            "the freeze in git, baseline_scope_raw_sha256 pins the baseline's scope model time)"
        )
    if not bars.meta.pin_tag.startswith(PIN_TAG_PREFIX):
        raise BarsUnpinned(
            f"{bars.path}: [meta].pin_tag is {bars.meta.pin_tag!r}; the pin tag is named "
            f"{PIN_TAG_PREFIX}<window> so a reader can find it without being told"
        )
    # A `report_only` row is EXEMPT from the leftover rule (lane P finding P-2). The rule's two
    # exits — "choose the number, or name the key" — are both closed to it, and neither closure
    # is an oversight:
    #
    #   * it carries NO number by design. Owner ruling R8 makes window 2's gated set
    #     `answer_language_violations` alone, so `task_fact_score`, `task_provenance_score`,
    #     `provenance_verified_fraction` and `ttft_p90_ms` gate nothing. A row that can never be
    #     a breach or a condition has no bar for the pin to have chosen, so its shipped 1e6 /
    #     -1.0 bound is not an unpinned bar — it is the absence of one, which is the point.
    #   * NAMING it inert is not a no-op, it is a deletion. `scorecard._inert_or_foreign_row`
    #     short-circuits on `is_inert` BEFORE the leg is read, so the naming renders the row
    #     with `candidate = None` / `incumbent = None` — stripping exactly the readings R8 keeps
    #     the row for ("renders with its numbers and NO verdict word").
    #
    # Narrow on purpose: it is the `report_only` FLAG that exempts, never the VALUE. A GATED row
    # sitting at its shipped inert value still refuses here, which is the only thing standing
    # between "this window gates on one bar" and a file that gates on nothing.
    leftover = [
        k
        for k in inert_bounds(bars)
        if k not in set(bars.meta.deliberately_inert) and not is_report_only(bars, k)
    ]
    if leftover:
        raise BarsUnpinned(
            f"{bars.path} says pinned = true but {leftover} still hold the SHIPPED INERT "
            "placeholder value — a bound nothing can breach is what an UNPINNED file says. "
            "Choose the number, or name the key in [meta].deliberately_inert and say why "
            "(a report_only row is exempt: it gates nothing, so it has no bar to choose, and "
            "naming it inert would strip the reading it exists to print)."
        )
    # The CONVERSE (round 1, MAJOR-1). Until now the M4 rule ran one way only — an inert VALUE
    # with no naming — and the naming itself was never checked against anything. That made
    # `[meta].deliberately_inert` a kill switch the moment its readers started acting on it: one
    # string would silence a bar carrying a CHOSEN number, with "left at a value nothing can
    # breach" printed over it. The naming means exactly one thing — "this bar is a bound nothing
    # can breach, and I left it there on purpose" — so a named key whose bound is NOT the
    # shipped inert value is a contradiction inside the pin, and the pin says which it meant.
    #
    # SCOPED TO `[tier2]`, which is the surface the naming now SILENCES (`scorecard._tier2`).
    # `[scope]` is deliberately left to its own, older and stricter mechanism: a
    # `scope.metric_a_bound` named inert at a chosen number is caught by the scorecard's M1/M2
    # rules (`_metric_a`), which re-run the pinned RULE against the probe rather than refusing
    # the file — the X rule can legitimately derive a bound for a bar the pin also calls inert.
    named_live = sorted(
        k
        for k in set(bars.meta.deliberately_inert)
        if k.startswith("tier2.") and k in SHIPPED_INERT and k not in set(inert_bounds(bars))
    )
    if named_live:
        raise BarsUnpinned(
            f"{bars.path} says pinned = true and names {named_live} in "
            "[meta].deliberately_inert, but each carries a CHOSEN value rather than its shipped "
            "inert one. Naming a key inert asserts that the bar is a bound nothing can breach, "
            "left there deliberately — it is not a way to stop a bar from gating. Choose one: "
            "put the key back at its shipped inert value, or drop it from "
            "[meta].deliberately_inert and let the number you wrote gate."
        )
    # The THIRD leg of the same contradiction (round 1, MAJOR-1). The P-2 exemption above made a
    # new state reachable that NO rule saw: a `[tier2]` row that is `report_only` AND named in
    # `[meta].deliberately_inert`. The leftover rule exempts it, and `named_live` only fires on a
    # CHOSEN value, so the pin accepted it — and then `is_inert` reads True and
    # `scorecard._inert_or_foreign_row` returns `('inert', None, None)` BEFORE the leg is read.
    # On the WIRED-reader path that skip row is appended and `emit` returns, never reaching the
    # `report_only` re-stamp, so the row renders with its numbers STRIPPED: exactly the deletion
    # P-2 was filed against, now silent where the leftover rule at least forced a written act.
    # (Only the no-reader fallback re-stamps an inert row to REPORT — the two paths disagree.)
    #
    # So the naming is refused outright rather than made harmless: a report-only row is never
    # inert. "Inert" means "this BAR is a bound nothing can breach, left there on purpose", and a
    # row that gates nothing has no bar to say that of. It needs no naming either — the leftover
    # rule already exempts it — so the only thing the naming can still do is destroy a reading.
    # ONE predicate throughout: this is `is_report_only`, the same `Bound.report_only` the render
    # branches on, rather than a second reader in the scorecard.
    named_report_only = sorted(
        k for k in set(bars.meta.deliberately_inert) if is_report_only(bars, k)
    )
    if named_report_only:
        raise BarsUnpinned(
            f"{bars.path} says pinned = true and names {named_report_only} in "
            "[meta].deliberately_inert, but each is a report_only row — and a report-only row is "
            "never inert: it gates nothing, so it has no bar to call a bound nothing can breach, "
            "and it is already exempt from the SHIPPED INERT rule. The naming adds nothing and "
            "STRIPS the row's numbers on every wired-reader render (scorecard._inert_or_foreign_row "
            "skips the leg before it is read). Drop it from [meta].deliberately_inert."
        )
    # m3: `[tier2].min_decode_tps` is the floor the throughput LEG applies while it runs; the
    # `throughput_abs_floor` BOUND is the same number read again by the scorecard. `load`
    # refuses them when they disagree, but a pinned file that simply omits the scalar sailed
    # through — and then the leg fell back to `km.toml [extraction]`, i.e. an admin-editable
    # value outside the sha, while the scorecard used the pinned one. One number, one source.
    # BOTH halves are required: the key NAMED in `[meta].deliberately_inert` (the written act)
    # and the bound actually SITTING at its shipped inert value (`inert_bounds`). Naming alone
    # would let a file carrying a real 46.5 floor skip the scalar by declaring the bar inert,
    # which is the opposite of what the naming means.
    floor_inert = _floor_is_inert(bars)
    if floor_inert and _ABS_FLOOR_BOUND in bars.tier2:
        # Audit row 43. The pair exists because ONE decode floor must not be read from two
        # sources. An INERT floor is not a decode floor at all — it is a bound nothing can
        # breach, left where it is by a written act of the pin — and the leg that would read
        # the scalar (`throughput`) cannot run in the window that names it inert. Demanding the
        # scalar there forces `min_decode_tps = 0.0` into the file: a decode floor of zero,
        # which is the one value that would silently pass a serve that had stopped decoding, on
        # a window where the number means nothing.
        skipped.append(
            f"[tier2].min_decode_tps beside [tier2].{_ABS_FLOOR_BOUND}: the bound is named in "
            "[meta].deliberately_inert, so it is not a decode floor and the throughput leg "
            "that would read the scalar does not run in this window"
        )
    if (
        not floor_inert
        and _ABS_FLOOR_BOUND in bars.tier2
        and "min_decode_tps" not in bars.tier2_scalars
    ):
        raise BarsUnpinned(
            f"{bars.path} says pinned = true and carries the {_ABS_FLOOR_BOUND} bound, but no "
            "bare [tier2].min_decode_tps. The throughput LEG reads that scalar as it runs and "
            "falls back to km.toml [extraction] — an admin-editable value the pin's sha does "
            "not cover — while the scorecard reads the bound. Set both to the same number."
        )
    # BEFORE the schema-1 early return, because the requirement is on the WINDOW (round 4, M1).
    # Below it, the one w1b pin the clause could not see was a SCHEMA-1 one — no metric A at all,
    # no metric B, no X, rated under design section 1.5 — which is further from PREREG section
    # 7.1 than the fixed level the clause was built to refuse, and is exactly what "never a
    # property of the schema" says cannot happen.
    window = window_of(bars)
    # BEFORE the schema-1 early return, for the same reason the X-rule clause is: the
    # requirement is on the WINDOW (which plane its soak loads), never on the schema.
    if window in SOAK_SECTION_WINDOWS:
        unruled = soak_missing(bars)
        if unruled:
            raise BarsUnpinned(
                f"{bars.path} says pinned = true for window {window!r} but [soak] does not "
                f"pre-register {unruled}. This window's soak load has no module constant "
                "(soak.WINDOW_LOAD leaves it None on purpose — the four numbers are the "
                "owner's, PREREG-e6-w2 [OPEN-2]), so this section IS the pre-registration the "
                "soak's door compares against. A pin without it freezes the window with its "
                "OI-289 precondition asserting nothing"
            )
    if window in RULE_REQUIRED_WINDOWS and bars.metric_a_bound_rule() is None:
        raise BarsUnpinned(
            f"{bars.path} says pinned = true for window {window!r} but carries no "
            f"[scope].{METRIC_A_BOUND_RULE_KEY}. This window pre-registers X as a RULE — "
            "s x the incumbent's own reading, with s written down before either arm runs "
            "(owner ruling S72 #2, PREREG-e6-1b.md section 7.1) — and a pin without it is the "
            "OTHER form: a fixed level, with nothing at the sitting to recompute the bound "
            "against. Pinning the rule means writing this window as [scope].schema = 2, which "
            "is where metric A exists at all. Pin the rule, or amend the pre-registration first"
        )
    if bars.scope_schema == 1:
        if not takes_probe:
            # OI-416, filed at the OI-292 lane (audit row 42). `[M9]` is one half of a two-bar
            # mechanism: `symmetry_all_labels` counts an agreeing EMPTY pair as agreement, and
            # the recall floor is what stops a silent model scoring 1.0 on it. Both bars belong
            # to a SCOPE PROBE. Demanding the floor of a window that runs no probe demands the
            # guard of a reading nobody takes — the very bar it guards is not gated here
            # either ([verdict].swap_requires_scope_rating is absent, so `_scope_rating`
            # returns NONE and withholds nothing).
            skipped.append(
                "[scope].emission_recall_floor_high > 0 ([M9]/OI-416): the symmetry reading it "
                "guards is a scope-probe reading, and this window runs no scope probe"
            )
            return _with_skips(bars, skipped)
        recall_floor = bars.scope.get("emission_recall_floor_high")
        if not isinstance(recall_floor, int | float) or float(recall_floor) <= 0:
            raise BarsUnpinned(
                f"{bars.path}: [scope].emission_recall_floor_high is {recall_floor!r}. "
                "symmetry_all_labels counts an agreeing EMPTY pair as agreement, so silence "
                "scores 1.0; the recall floor is the only bar that makes silence fail. A floor "
                "of zero (or less) pins a symmetry bar that a model emitting nothing passes."
            )
        return _with_skips(bars, skipped)

    missing_scope = [k for k in SCHEMA2_SCOPE_KEYS if k not in bars.scope]
    if missing_scope:
        raise BarsUnpinned(
            f"{bars.path} says pinned = true with [scope].schema = 2 but {missing_scope} are "
            "missing — rule 3 v2 is a conjunction of metric A (per-100 AND the family bound), "
            "metric B and the realcorpus row, and a term with no bar cannot be applied"
        )
    silence = bars.tier2.get(_SILENCE_BOUND)
    if silence is None or not math.isfinite(silence.bound):
        raise BarsUnpinned(
            f"{bars.path}: [scope].schema = 2 pins a rating in which NEITHER metric A nor "
            f"metric B penalises silence, so the [tier2].{_SILENCE_BOUND} bound is the "
            "mechanism that does — and it is "
            + ("absent" if silence is None else f"{silence.bound!r}, not a finite bound")
            + ". A terser model with no floor on silver-fact recall rates HIGH by saying less."
        )
    if any(n.startswith(_OCR_BOUND_PREFIX) for n in bars.tier2) and not [
        s for s in bars.meta.ocr_pack_sha256 if s.strip()
    ]:
        raise BarsUnpinned(
            f"{bars.path} says pinned = true and carries OCR bound(s), but "
            "[meta].ocr_pack_sha256 is blank. The pack IS the bar's largest mover (plan "
            "section 2.7): the arms' recorded pack shas are compared against this list, and "
            "without it nothing stops the pack changing between the incumbent's leg and the "
            "candidate's `[Y1]`."
        )
    problems = _probe_refusals(bars)
    if problems:
        raise BarsUnpinned(
            f"{bars.path}: construct validity (plan section 2.5 `[M10]`) — " + "; ".join(problems)
        )
    return _with_skips(bars, skipped)


# ------------------------------------------------------------------ the git anchor (Fable B1)


def bars_rel(window: str) -> str:
    """The repo-relative path of ``window``'s bars file. Raises `UnknownWindow`."""
    try:
        return _BARS_REL[window]
    except KeyError:
        raise UnknownWindow(window) from None


def overlay_rel(window: str) -> str:
    """The repo-relative path of ``window``'s scope alias overlay. Raises `UnknownWindow`."""
    try:
        return _OVERLAY_REL[window]
    except KeyError:
        raise UnknownWindow(window) from None


def canonical_bars(window: str, repo_root: Path | str = REPO_ROOT) -> Path:
    return Path(repo_root) / bars_rel(window)


def canonical_overlay(window: str, repo_root: Path | str = REPO_ROOT) -> Path:
    return Path(repo_root) / overlay_rel(window)


def template_bars(repo_root: Path | str = REPO_ROOT) -> Path:
    """The never-canonical shape file `SHIPPED_INERT` snapshots."""
    return Path(repo_root) / TEMPLATE_BARS_REL


def is_canonical(path: Path | str, rel: str, repo_root: Path | str = REPO_ROOT) -> bool:
    """True when ``path`` IS the repo's ``rel`` file. Absolute or relative spellings both work."""
    try:
        return Path(path).resolve() == (Path(repo_root) / rel).resolve()
    except OSError:  # pragma: no cover - a path that cannot be resolved is not canonical
        return False


def pin_tag_for(window: str) -> str:
    """The tag name a pin for ``window`` must carry. Raises `UnknownWindow`."""
    bars_rel(window)  # a tag for a window with no bars file anchors nothing
    return f"{PIN_TAG_PREFIX}{window}"


def _git(repo_root: Path | str, *args: str) -> tuple[int, str, str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitFreezeBroken(
            f"git is not usable in {repo_root} ({exc}) — the pin's freeze is anchored in git, so "
            "a reading taken where git cannot be read is not admissible"
        ) from exc
    return out.returncode, out.stdout.strip(), out.stderr.strip()


def commit_of(ref: str, repo_root: Path | str = REPO_ROOT) -> str | None:
    """The commit ``ref`` resolves to, or None."""
    code, out, _ = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return (out or None) if code == 0 else None


def is_ancestor(ancestor: str, descendant: str, repo_root: Path | str = REPO_ROOT) -> bool:
    code, _, _ = _git(repo_root, "merge-base", "--is-ancestor", ancestor, descendant)
    return code == 0


def tag_object_sha(tag: str, repo_root: Path | str = REPO_ROOT) -> str | None:
    """The tag OBJECT's sha (``rev-parse refs/tags/<tag>``), not the commit it points at `[M1]`.

    An annotated tag is its own object, so this changes when the tag is re-created — including
    a ``tag -f`` that re-points it at the same commit with a different message. That is the sha
    the arm record freezes and the scorecard re-checks.
    """
    code, out, _ = _git(repo_root, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")
    return (out or None) if code == 0 else None


def remote_tag_object_sha(tag: str, repo_root: Path | str = REPO_ROOT) -> str | None:
    """The tag object sha ``origin`` publishes for ``tag``, or None when origin cannot be read.

    ``ls-remote --tags origin refs/tags/<tag>`` prints the TAG OBJECT sha for an annotated tag
    (``refs/tags/<t>^{}`` is the separate line carrying the commit), which is what we want.
    """
    code, out, _ = _git(repo_root, "ls-remote", "--tags", "origin", f"refs/tags/{tag}")
    if code != 0:
        return None
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == f"refs/tags/{tag}":
            return sha.strip() or None
    return None


def check_git_freeze(
    bars: Bars,
    *,
    window: str,
    repo_root: Path | str = REPO_ROOT,
    allow_unpushed_tag: bool = False,
) -> dict:
    """Raise `GitFreezeBroken` unless the pin still holds IN GIT. Returns what it verified.

    Five questions, and the run root cannot answer any of them:

    1. Does the annotated tag ``[meta].pin_tag`` exist, and is it the tag for THIS window?
    2. Has any commit since that tag touched `bars.toml` or the overlay?
    3. Is either file dirty in the working tree right now?
    4. Is ``[meta].pinned_commit`` (the pin commit's PARENT) an ancestor of the tag?
    5. `[M1]` Does ``origin`` publish the SAME tag object?

    Question 5 is what makes the anchor an anchor. A local annotated tag is a MUTABLE ref: the
    operator who owns the checkout can re-point it, and every check above would still pass
    because all of them are asked of the moved tag. Verifying against the REMOTE makes moving
    the pin a two-party act with a visible force-push. An unreachable ``origin`` is a refusal
    too, not a pass — "I could not check" is not "it holds".

    ``allow_unpushed_tag`` exists ONLY for the test fixture's throwaway repository, which has no
    remote at all. It is deliberately NOT reachable from any CLI: an operator who could pass it
    could move the tag freely, which is precisely what question 5 exists to prevent.
    """
    tag = bars.meta.pin_tag
    expected = pin_tag_for(window)
    if tag != expected:
        raise GitFreezeBroken(
            f"[meta].pin_tag is {tag!r} but this reading is for window {window!r}, whose pin tag "
            f"is {expected!r} — one pin per serving window (PREREG §8 [G-carry])"
        )
    code, kind, _ = _git(repo_root, "cat-file", "-t", tag)
    if code != 0:
        raise GitFreezeBroken(
            f"the pin tag {tag!r} does not exist in {repo_root} — the bars claim a pin whose "
            "anchor is not in this repository"
        )
    if kind != "tag":
        raise GitFreezeBroken(
            f"the pin tag {tag!r} is a {kind!r}, not an ANNOTATED tag — a lightweight tag carries "
            "no tagger, date or message, so it records nothing about who pinned what and when"
        )
    tag_commit = commit_of(tag, repo_root)
    if tag_commit is None:  # pragma: no cover - cat-file succeeded above
        raise GitFreezeBroken(f"the pin tag {tag!r} does not resolve to a commit")

    # `[V5]`: the frozen set is THIS window's two files. A global pair made the next window's
    # pin commit a post-tag commit on the previous window's frozen paths.
    paths = [bars_rel(window), overlay_rel(window)]
    code, moved, err = _git(repo_root, "log", "--oneline", f"{tag}..HEAD", "--", *paths)
    if code != 0:
        raise GitFreezeBroken(f"git log {tag}..HEAD failed: {err}")
    if moved:
        raise GitFreezeBroken(
            f"{len(moved.splitlines())} commit(s) after the pin tag {tag!r} touched "
            f"{paths}:\n{moved}\nPre-registered bars never move mid-campaign; a bar that turned "
            "out to be wrong is recorded as wrong against the reading it produced (PREREG §1.3)"
        )
    code, dirty, err = _git(repo_root, "status", "--porcelain", "--", *paths)
    if code != 0:  # pragma: no cover - status failing is a broken checkout
        raise GitFreezeBroken(f"git status failed: {err}")
    if dirty:
        raise GitFreezeBroken(
            f"the pinned files are dirty in the working tree:\n{dirty}\nThe sha the scorecard "
            "hashes is the file on disk; an uncommitted edit is an unrecorded bar"
        )
    if not is_ancestor(bars.meta.pinned_commit, tag_commit, repo_root):
        raise GitFreezeBroken(
            f"[meta].pinned_commit {bars.meta.pinned_commit!r} is not an ancestor of the pin tag "
            f"{tag!r} ({tag_commit}). pinned_commit is the pin commit's PARENT — the commit that "
            "existed when the value was written, which is why the field can be checked at all"
        )
    local_object = tag_object_sha(tag, repo_root)
    remote_object = None
    if not allow_unpushed_tag:
        remote_object = remote_tag_object_sha(tag, repo_root)
        if remote_object is None:
            raise GitFreezeBroken(
                f"origin publishes no tag {tag!r} (or is unreachable) — the pin's anchor is a "
                "LOCAL ref until it is pushed, and a local annotated tag can be re-pointed by "
                f"one person. Push it (`push origin {tag}`) before scoring, and re-run"
            )
        if remote_object != local_object:
            raise GitFreezeBroken(
                f"the pin tag {tag!r} differs between here ({local_object}) and origin "
                f"({remote_object}) — the tag was re-created on one side, so the two checkouts "
                "do not agree on what was pinned"
            )
    return {
        "pin_tag": tag,
        "pin_tag_commit": tag_commit,
        "pin_tag_object": local_object,
        "pin_tag_object_remote": remote_object,
        "pinned_commit": bars.meta.pinned_commit,
    }
