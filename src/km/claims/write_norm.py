"""A14 (OI-157) + B-ii (OI-249) — the WRITE-TIME ``value_norm`` normaliser.

**What this fixes.** The extractor model does unit arithmetic in-token and writes the result into
``value_norm.si``. Session 19 measured the cost on the labelled quantity set: the stored ``si`` is
wrong for **25.6 % of RU quantity claims** (EN 4.3 %), and 93 % of those errors are off by more
than three orders of magnitude. Session 29 landed the deterministic converter
(:func:`km.claims.si_units.si_recompute`) at COMPARE time and a store-side backfill tool — but
nothing ever called either at WRITE time, so every freshly minted claim still carried the model's
arithmetic. **D-IMPL-240 A14 (owner, session 67) ruled the root-cause fix: ``si`` is derived by
CODE from ``mag`` + ``unit`` at the claim-staging choke point; the model's value is never trusted
and is kept only for audit.** B-ii ruled the sibling: a new range-phrased claim is minted as an
INTERVAL at the same choke point instead of landing scalar and waiting for a batch pass.

**This module adds no decision rules.** Both existing planners are called verbatim —
:func:`km.claims.renorm.plan_renorm` (six ``bounds.py`` refusals) and
:func:`km.claims.si_backfill.plan_backfill` (five refusals, including the calendar-year guard the
first live dry run bought at the price of nearly writing 6.17e10 s over ``value_raw='1956'``).
What this module owns is the ORDER, the stamping, and the audit shape. A rule that is not in one
of those two planners does not belong here; adding one here would put the write path and the
compare path on different truths, which is the failure OI-157 already is.

**Three deliberate deviations, each recorded rather than quiet:**

1. **The agreeing majority is STAMPED.** ``plan_backfill`` returns ``unchanged`` inside
   ``_UNCHANGED_REL`` and the backfill TOOL writes nothing — an anti-churn device for a mass
   ``UPDATE`` of live rows. At write time there is no churn to avoid, and leaving ~77 % of claims
   unstamped would make "is this ``si`` code-derived?" unanswerable per row, which is the exact
   opposite of what the ruling asks for. So an agreeing row gets ``si_source``/``si_dimension``
   too, and the census calls it ``si_confirmed``.
2. **An abstention KEEPS the model's ``si``** and records :data:`SI_ABSTAIN_KEY` beside it.
   Deleting it was rejected on measurement: :func:`km.claims.compare.values_conflict` and
   :func:`km.claims.identity._quantity_value_part` both read a missing ``si`` as "no verdict / no
   cluster", so a deletion would silently decluster and de-adjudicate ~3 % of quantity claims.
   Marking beats deleting; the mark is what makes it discoverable.
3. **Multiplier recovery is OFF and its candidates are MARKED** (:data:`MULT_CAND_KEY`), per the
   ruling. The row marker turns the post-drain reviewed ON pass into a ``SELECT`` over an
   enumerated population instead of a re-derivation of one.

**``si`` is DIMENSION-CANONICAL, not display-scaled.** "8 octets" becomes ``si=64`` with
``si_dimension="bit"``; "three-year" becomes ``si=94672800`` with ``si_dimension="s"``. **No
consumer may read a bare ``si`` without its ``si_dimension``** — the field is dimension-free by
history and only the stamp makes two numbers in that column comparable. Rendered answers are
unaffected: pages project ``value_raw`` verbatim (``km.synth.project``), so this changes
comparability and identity, never display.

**It changes claim IDENTITY.** ``norm_key``'s ``value_norm`` fallback (reached when
``recompute_value`` abstains on prose) reads ``si``, so ~2.8 % of quantity claims cluster on a
different key after this lands — measured on the frozen session-19 set, pre-registered in the
D-IMPL entry. That is why the two flags are ``km.toml``-only by the ``claims.`` prefix (the
OI-204 / OI-147 identity-lever rule): one admin PUT plus a worker restart must never be able to
re-key clusters, in either direction. On a FRESH mint nothing is re-keyed — the corpus is simply
clustered on the better-conditioned key from the start.

Pure: it decides and it counts. The audit row is written by ``resolve._commit``, the phase that
may write.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from km.claims import renorm, si_backfill, value_shape
from km.claims.si_units import si_recompute
from km.common.config import cfg_value

#: Stamped into every ``claim.si_normalize`` audit row. Bump it when the DERIVATION changes (a
#: new planner, a changed order) — never for a rendering or counter change, or the ledger stops
#: being a record of which code decided which document.
#: v2 (session 118, OI-317): the glued-'k' range rule re-derives ``si`` on a range like
#: "between 18 Hz and 22k Hz" — a derivation change, so the stamp moves.
#: v3 (session 134, OI-554): the multiplier-recovery classifier now holds a fresh prefixed
#: mint (``Mt``/``TWh``/...) as ``multiplier_in_unit`` in BOTH lever states instead of marking
#: it ``multiplier_candidate`` — a changed verdict for a row class (the 1e6/1e9 double-count
#: fix), so the stamp moves again. ``si`` values on the frozen session-19 set are byte-identical;
#: the census re-classification is recorded in the replay gate.
WRITE_NORM_VERSION = "write-norm-v3"

#: Why code could not derive ``si``. Present ⇒ the ``si`` on this row is the extractor's.
SI_ABSTAIN_KEY = "si_abstain_reason"

#: ``{"factor": 1e6, "token": "млн"}`` — the scale word this claim dropped. Recovery is RULED
#: OFF at write time, so a row carrying this key is still wrong by that factor, on purpose, and
#: the post-drain reviewed ON pass selects on ``value_norm ? 'si_multiplier_candidate'``.
#:
#: ⚠ **One subset does NOT mean that** (OI-299): an INTERVAL row whose marker carries
#: ``unapplied_reason`` is a range whose trailing scale word was found and NOT applied because
#: the label's leading SI prefix may carry the factor — ``unit_prefix_carries`` when the
#: extractor's ``mag`` says it does, ``unit_prefix_ambiguous`` when nothing settles it. Such a
#: row MAY be right exactly as it stands, and no ruled instrument repairs it — ``plan_backfill``
#: refuses every interval shape at refusal 4 before any multiplier logic runs. So the ON pass
#: must read ``unapplied_reason`` before acting on ``factor``, and this subset is counted under
#: its OWN census key (:data:`MULT_UNAPPLIED_KEY`), never inside ``multiplier_candidates``.
MULT_CAND_KEY = "si_multiplier_candidate"

#: The census/ledger key for that subset — separate because it has the OPPOSITE meaning to a
#: multiplier candidate: "code found a scale word and did not apply it", not "this row is wrong
#: by this factor". Folding the two would inflate the `km status` candidates count with rows of
#: the opposite sense (Fable round 1, M3).
MULT_UNAPPLIED_KEY = "multiplier_unapplied_ambiguous"

#: The named reasons stamped inside the marker for that subset — ``value_shape``'s, so the
#: vocabulary cannot drift from the verdict that produced it.
MULT_UNAPPLIED_REASONS = value_shape.UNAPPLIED_REASONS

#: ``si_source`` for a row whose ``si`` is still the model's (an abstention). The complementary
#: value is ``si_backfill.SI_SOURCE_VALUE`` ("si_recompute").
SI_SOURCE_EXTRACTOR = "extractor"

#: Bounded audit examples. A 400-claim document must not write a megabyte of jsonb; six is the
#: ``BackfillCensus.max_examples`` precedent.
MAX_DISAGREEMENT_EXAMPLES = 6
MAX_CANDIDATE_EXAMPLES = 3

#: The three km.toml keys, dotted. Named once so the "not admin-editable" test cannot drift from
#: the readers below.
SI_NORMALIZE_KEY = "claims.write_time_si_normalize"
INTERVAL_MINT_KEY = "claims.write_time_interval_mint"
MULTIPLIER_RECOVERY_KEY = "claims.write_time_multiplier_recovery"
CONFIG_KEYS = (SI_NORMALIZE_KEY, INTERVAL_MINT_KEY, MULTIPLIER_RECOVERY_KEY)

#: Code defaults, mirrored in-module (the ``km.claims.filing`` precedent) so a stale or truncated
#: km.toml can never crash the resolve stage — and so the DARK state is the default. An identity
#: lever that defaults ON would be enabled by an accident of packaging.
SI_NORMALIZE_DEFAULT: bool = False
INTERVAL_MINT_DEFAULT: bool = False
MULTIPLIER_RECOVERY_DEFAULT: bool = False

__all__ = [
    "CONFIG_KEYS",
    "MAX_CANDIDATE_EXAMPLES",
    "MAX_DISAGREEMENT_EXAMPLES",
    "MULT_CAND_KEY",
    "MULT_UNAPPLIED_KEY",
    "MULT_UNAPPLIED_REASONS",
    "SI_ABSTAIN_KEY",
    "SI_SOURCE_EXTRACTOR",
    "WRITE_NORM_VERSION",
    "WriteNormDecision",
    "WriteNormReport",
    "interval_mint_enabled",
    "multiplier_recovery_enabled",
    "normalize_claim_value_norm",
    "si_normalize_enabled",
]


def si_normalize_enabled(cfg: dict) -> bool:
    return bool(cfg_value(cfg, SI_NORMALIZE_KEY, SI_NORMALIZE_DEFAULT))


def interval_mint_enabled(cfg: dict) -> bool:
    return bool(cfg_value(cfg, INTERVAL_MINT_KEY, INTERVAL_MINT_DEFAULT))


def multiplier_recovery_enabled(cfg: dict) -> bool:
    return bool(cfg_value(cfg, MULTIPLIER_RECOVERY_KEY, MULTIPLIER_RECOVERY_DEFAULT))


# --------------------------------------------------------------------------- the decision


@dataclass(frozen=True, slots=True)
class WriteNormDecision:
    """What the write-time normaliser does to ONE staged claim's ``value_norm``.

    ``value_norm is None`` means **leave the staged record exactly as it is** — the hook writes
    nothing. It is the outcome for a non-quantity claim and for both flags off, and it is
    deliberately distinct from "an abstention", which DOES write (the abstain stamp).
    """

    #: ``interval`` · ``si_rewritten`` · ``si_derived`` · ``si_confirmed`` · ``abstain`` ·
    #: ``already_interval`` · ``not_quantity`` · ``flags_off`` · ``si_disabled``.
    action: str
    #: The PLANNER's reason string, verbatim — ``interval_derived``, ``si_recomputed``,
    #: ``multiplier_candidate``, ``already_correct``, ``unresolvable_unit``,
    #: ``calendar_year_not_duration``, ``ambiguous_denominator``, ``no_magnitude``,
    #: ``bounds_refusal``, ``extractor_envelope``, ``already_shaped``, ``not_a_range``, …
    reason: str
    value_norm: dict | None
    model_si: float | None = None
    code_si: float | None = None
    dimension: str | None = None
    multiplier_candidate: tuple[float, str] | None = None
    #: OI-299: a trailing scale word this module found on a RANGE and did NOT apply, because
    #: the label may carry it as an SI prefix. Deliberately NOT ``multiplier_candidate``:
    #: different meaning, own counter, own census key.
    multiplier_unapplied: tuple[float, str] | None = None
    #: Which of :data:`MULT_UNAPPLIED_REASONS` that verdict was.
    multiplier_unapplied_reason: str | None = None

    #: The outcomes the census counts as ``examined`` — a quantity claim this module actually
    #: read and decided. ``not_quantity`` is not one: counting it would inflate ``examined``
    #: with rows no rule ever looked at.
    DECIDED_ACTIONS = (
        "interval",
        "si_rewritten",
        "si_derived",
        "si_confirmed",
        "abstain",
        "already_interval",
    )

    #: The outcomes that mean **this document had quantity claims to normalise**, decided or
    #: not. ``flags_off``/``si_disabled`` decide nothing — which is exactly why they have to be
    #: counted somewhere: keyed on ``examined`` alone (fold round 2, F1) a switched-off fix
    #: wrote NO audit row at all, and the status probe then read either a stale OK row or
    #: "no resolve recorded", also OK. The row IS the marker; a dark lever must still write it.
    SEEN_ACTIONS = (*DECIDED_ACTIONS, "flags_off", "si_disabled")

    @property
    def decided(self) -> bool:
        return self.action in self.DECIDED_ACTIONS

    @property
    def seen(self) -> bool:
        return self.action in self.SEEN_ACTIONS


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _log10_ratio(code_si: float | None, model_si: float | None) -> float | None:
    """``log10(|code/model|)`` — what makes "wrong by three orders of magnitude" readable.

    ``None`` whenever the ratio is undefined (a zero or absent pole), never 0.0: a fabricated
    zero would read as "agreement" in the one field an operator scans for disagreement.
    """
    if code_si is None or model_si is None or code_si == 0.0 or model_si == 0.0:
        return None
    return math.log10(abs(code_si / model_si))


def normalize_claim_value_norm(
    value_type: str | None,
    value_raw: str | None,
    value_norm: object,
    *,
    intervals: bool,
    si: bool,
    recover_multipliers: bool = False,
) -> WriteNormDecision:
    """Decide the write-time rewrite for ONE staged claim. Pure; never raises.

    Order is load-bearing and pinned by test: **B-ii (interval) first, A14 (si) second.**
    ``interval_value_norm`` already derives ``si`` from the BOUND endpoint through
    ``si_recompute``, so a minted interval is A14-compliant by construction; and
    ``plan_backfill`` refuses an interval shape outright (refusal 4, OI-147/F7) because it
    rewrites ``si`` from ``mag`` alone and would leave ``si_lo``/``si_hi`` stale beside it.
    Running A14 first would therefore either lose the interval or produce an internally
    inconsistent one.
    """
    # The quantity gate runs FIRST, before the flags: `flags_off` is what makes a document
    # write its "the fix is switched off" census row (F1), and a text-only document must never
    # write one. A non-quantity claim is not this module's business in either lever state.
    if value_type != "quantity" or not isinstance(value_norm, dict):
        return WriteNormDecision("not_quantity", "not_a_quantity_claim", None)
    if not intervals and not si:
        return WriteNormDecision("flags_off", "disabled", None)

    model_si = _finite(value_norm.get("si"))

    if intervals:
        d = renorm.plan_renorm(value_norm, value_raw)
        if d.action == "update" and d.new_value_norm is not None:
            out = d.new_value_norm
            rec = si_recompute(out.get("mag"), out.get("unit"))
            # F3 (fold round 2). B-ii runs BEFORE the only guard that knows about calendar
            # years, so a year RANGE used to mint an interval spanning 6.17e10…6.19e10 s —
            # the write the bare-year refusal exists to prevent, one shape over. The predicate
            # is `si_backfill`'s, not a second one: refuse to mint and fall through, where
            # `plan_backfill` now applies the SAME rule and abstains by name.
            calendar_year_range = (
                rec is not None
                and rec.dimension == si_backfill.TIME_DIMENSION
                and si_backfill.looks_like_calendar_year(value_raw)
            )
            if not calendar_year_range:
                # F2 (fold round 2): STAMP the mint. `interval_value_norm` derives `si` from
                # the bound through this same `si_recompute` call, so the stamp states a
                # derivation that actually happened — and without it the whole B-ii population
                # carried a bare `si`, which binding A14-8 forbids reading.
                if rec is not None:
                    out[si_backfill.SI_SOURCE_KEY] = si_backfill.SI_SOURCE_VALUE
                    out[si_backfill.SI_DIMENSION_KEY] = rec.dimension
                # OI-299: the mint consumes a scale word that trails the range, EXCEPT where
                # the label may already carry it as an SI prefix (`kUSD/kW` vs `kW` — no label
                # can settle which). That residue used to leave the interval branch before any
                # marker was stamped, so it was neither corrected nor findable. It is now
                # enumerable, with the reason NAMED: unlike the scalar population this key
                # marks, an ambiguous row may be right as it stands, so a future ON pass must
                # read `unapplied_reason` before acting on the factor.
                unapplied = value_shape.unapplied_scale(
                    value_raw, out.get("unit"), value_norm.get("mag")
                )
                if unapplied is not None:
                    out[MULT_CAND_KEY] = {
                        "factor": unapplied[0],
                        "token": unapplied[1],
                        "unapplied_reason": unapplied[2],
                    }
                return WriteNormDecision(
                    "interval",
                    d.reason,
                    out,
                    model_si=model_si,
                    code_si=_finite(out.get("si")),
                    dimension=rec.dimension if rec is not None else None,
                    multiplier_unapplied=unapplied[:2] if unapplied else None,
                    multiplier_unapplied_reason=unapplied[2] if unapplied else None,
                )
        if not si:
            # Intervals on, SI off: a non-range claim is not this pass's business. Named
            # distinctly from `not_quantity` so a census can never read "we looked and found
            # nothing" where the truth is "that half was switched off".
            return WriteNormDecision("si_disabled", d.reason, None)

    b = si_backfill.plan_backfill(value_norm, value_raw, recover_multipliers=recover_multipliers)
    cand = (
        si_backfill.multiplier_candidate(value_raw, value_norm.get("mag"), value_norm.get("unit"))
        if b.reason == "multiplier_candidate"
        else None
    )

    if b.action == "update":
        out = b.apply(value_norm)
        if cand is not None:
            out[MULT_CAND_KEY] = {"factor": cand[0], "token": cand[1]}
        return WriteNormDecision(
            # F9 (fold round 2): "the model was wrong" and "the model said nothing" are
            # different facts. `si_rewritten` and the `disagreements` list are read as the
            # former, so a row that never carried an extractor `si` is counted as
            # `si_derived` — decided and stamped exactly the same, just not accused.
            "si_rewritten" if b.old_si is not None else "si_derived",
            b.reason,
            out,
            model_si=b.old_si,
            code_si=b.new_si,
            dimension=b.dimension,
            multiplier_candidate=cand,
        )

    if b.action == "unchanged":
        # Deviation 1 (module docstring): stamp the agreeing majority. `apply` refuses a
        # non-`update` decision by design, so the stamp is built here from the same fields.
        out = dict(value_norm)
        if si_backfill.SI_EXTRACTOR_KEY not in out:
            out[si_backfill.SI_EXTRACTOR_KEY] = b.old_si
        if b.new_si is not None:
            out["si"] = b.new_si
        out[si_backfill.SI_SOURCE_KEY] = si_backfill.SI_SOURCE_VALUE
        out[si_backfill.SI_DIMENSION_KEY] = b.dimension
        out.pop(SI_ABSTAIN_KEY, None)
        if cand is not None:
            out[MULT_CAND_KEY] = {"factor": cand[0], "token": cand[1]}
        return WriteNormDecision(
            "si_confirmed",
            b.reason,
            out,
            model_si=b.old_si,
            code_si=b.new_si,
            dimension=b.dimension,
            multiplier_candidate=cand,
        )

    # F2 (fold round 2): `plan_backfill`'s refusal 4 is "this row is ALREADY an interval",
    # which is not an abstention about the model's arithmetic — the `si` on that row was
    # written by `si_recompute` from the bound. Stamping `si_source="extractor"` over it (the
    # pre-fold behaviour) was a false provenance statement, and it fired on every re-pass over
    # a minted row. A named no-op instead: nothing is written, and the census can see it.
    if b.reason == "interval_shape":
        return WriteNormDecision("already_interval", b.reason, None, model_si=model_si)

    # Deviation 2: an abstention MARKS, it never deletes. `si` (if the model gave one) stays
    # exactly as staged so nothing declusters, and the reason says why code would not touch it.
    out = dict(value_norm)
    out[SI_ABSTAIN_KEY] = b.reason
    out[si_backfill.SI_SOURCE_KEY] = SI_SOURCE_EXTRACTOR
    return WriteNormDecision(
        "abstain",
        b.reason,
        out,
        model_si=b.old_si,
        code_si=None,
        dimension=None,
    )


# --------------------------------------------------------------------------- the census


@dataclass
class WriteNormReport:
    """Per-document tally of :class:`WriteNormDecision`\\ s → the ``claim.si_normalize`` audit ref.

    Pure and DB-free so the ref shape is unit-testable without a database, and bounded so a
    400-claim document cannot write a megabyte of jsonb.
    """

    examined: int = 0
    #: Quantity claims this module SAW, decided or skipped for a dark lever. What
    #: :meth:`should_audit` keys on — see :data:`WriteNormDecision.SEEN_ACTIONS`.
    seen_quantity: int = 0
    by_action: dict[str, int] = field(default_factory=dict)
    by_reason: dict[str, int] = field(default_factory=dict)
    multiplier_candidates: int = 0
    #: OI-299's subset, counted apart from ``multiplier_candidates`` on purpose (M3). Both
    #: non-applied prefix verdicts land here (round 2, N1); ``by_unapplied_reason`` splits them.
    multiplier_unapplied_ambiguous: int = 0
    by_unapplied_reason: dict[str, int] = field(default_factory=dict)
    disagreements: list[dict] = field(default_factory=list)
    multiplier_candidate_examples: list[dict] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)

    def configure(self, *, si: bool, intervals: bool, multipliers: bool) -> None:
        """Record WHICH levers were in force for this document.

        In the ledger rather than inferred from km.toml at read time: a row read six months from
        now must say what the code did, not what the config says on the day it is read.
        """
        self.flags = {
            "si": bool(si),
            "intervals": bool(intervals),
            "multipliers": bool(multipliers),
        }

    def record(self, claim_id: str, rec: dict, d: WriteNormDecision) -> None:
        if not d.seen:
            return
        self.seen_quantity += 1
        self.by_action[d.action] = self.by_action.get(d.action, 0) + 1
        self.by_reason[d.reason] = self.by_reason.get(d.reason, 0) + 1
        if not d.decided:
            return
        self.examined += 1

        if d.action == "si_rewritten" and len(self.disagreements) < MAX_DISAGREEMENT_EXAMPLES:
            self.disagreements.append(
                {
                    "claim_id": claim_id,
                    "language": rec.get("language"),
                    "value_raw": rec.get("value_raw"),
                    "si_extractor": d.model_si,
                    "si": d.code_si,
                    "si_dimension": d.dimension,
                    "log10_ratio": _log10_ratio(d.code_si, d.model_si),
                    "reason": d.reason,
                }
            )
        if d.multiplier_unapplied is not None:
            self.multiplier_unapplied_ambiguous += 1
            reason = d.multiplier_unapplied_reason or "unknown"
            self.by_unapplied_reason[reason] = self.by_unapplied_reason.get(reason, 0) + 1
        if d.multiplier_candidate is not None:
            self.multiplier_candidates += 1
            if len(self.multiplier_candidate_examples) < MAX_CANDIDATE_EXAMPLES:
                factor, token = d.multiplier_candidate
                self.multiplier_candidate_examples.append(
                    {
                        "claim_id": claim_id,
                        "value_raw": rec.get("value_raw"),
                        "factor": factor,
                        "token": token,
                    }
                )

    def should_audit(self) -> bool:
        """No quantity claims ⇒ no row. A text-only document leaves the ledger alone.

        Keyed on ``seen_quantity``, NOT on ``examined`` (fold round 2, F1): with both levers
        dark nothing is decided, so an ``examined``-keyed row was never written and the status
        probe's "levers OFF" branch could not fire from a real resolve. A document with
        quantity claims writes its row in every lever state; what changes is what the row says.
        """
        return self.seen_quantity > 0

    def audit_ref(self, *, doc_id: Any, run_id: Any, rv: str) -> dict:
        return {
            "doc_id": str(doc_id),
            "run_id": str(run_id) if run_id else None,
            "resolver_version": rv,
            "write_norm_version": WRITE_NORM_VERSION,
            "flags": dict(self.flags),
            "seen_quantity": self.seen_quantity,
            "examined": self.examined,
            "skipped_dark": (
                self.by_action.get("flags_off", 0) + self.by_action.get("si_disabled", 0)
            ),
            "interval_minted": self.by_action.get("interval", 0),
            "already_interval": self.by_action.get("already_interval", 0),
            "si_rewritten": self.by_action.get("si_rewritten", 0),
            "si_derived": self.by_action.get("si_derived", 0),
            "si_confirmed": self.by_action.get("si_confirmed", 0),
            "abstain": self.by_action.get("abstain", 0),
            "by_reason": dict(self.by_reason),
            "multiplier_candidates": self.multiplier_candidates,
            MULT_UNAPPLIED_KEY: self.multiplier_unapplied_ambiguous,
            "by_unapplied_reason": dict(self.by_unapplied_reason),
            "disagreements": list(self.disagreements),
            "multiplier_candidate_examples": list(self.multiplier_candidate_examples),
        }
