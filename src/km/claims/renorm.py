"""OI-147 T4/T5 — the one-shot interval renormalization and its tension sweep.

**T4 — ``renormalize_intervals``.** For every ``value_type='quantity'`` claim whose
``value_raw`` matches one of ``bounds._RANGE_RES``, rewrite ``value_norm`` into the
interval shape (:func:`km.claims.value_shape.interval_value_norm`). Model-free and
deterministic; all six ``bounds.py`` refusals are inherited verbatim and **an abstention
leaves the claim exactly as it is today**. Precedent for the whole shape —
compare-time-first, store-side backfill separate, dry-run default, ``--apply`` explicit,
revert ledger — is ``km.claims.si_backfill`` + ``eval/tools/oi157_si_backfill.py``
(OI-157 residual (a)).

**T5 — ``sweep_interval_tensions``.** Re-decides the tensions whose poles the rewrite
touched, and marks the ones that no longer conflict ``dismissed_spurious = true``.

Four things it will never do (design §4.3, invariant 3, M30 / contract row 14):

* **never delete a tension.** ``dismissed_spurious = true`` is the compliant path; the node
  survives, visible and reversible.
* **never write ``claims.superseded_by``.** Only a person, or the certified conflict plane on
  document evidence that code checks, sets it (invariant 3); a machine
  dismissal of a machine-minted tension is not a supersession.
* **never touch a human-adjudicated node.** The §4.3.3 halt predicate is ONE expression
  (:data:`HALT_PREDICATE_SQL`) shared by the census and the guard: a candidate matching
  ``visibility='user'`` OR ``dismissed_spurious`` OR an adjudicated ``status`` OR ANY
  non-``system:%`` audit-actor touch **halts the whole sweep**, which is then listed for the
  owner. It does not skip the row and carry on — a human in scope means the machine has no
  business running at all.
* **never advance ``status``.** ``dismissed_spurious`` is the verdict axis, deliberately
  separate from the lifecycle status (0001 schema, contract row 14).

⚠ **The sweep is deliberately NOT idempotent.** ``dismissed_spurious = true`` is one of the
four halt arms, so a second run over a corpus this sweep has already applied to **halts** on
its own prior dismissals. That is the design's predicate taken literally (§4.3.3, Fable F4),
and it is the safe direction: "some of these nodes already carry a dismissal verdict" is
exactly the state a machine should stop in and hand back to the owner. Re-running after a
successful apply is therefore expected to exit on the halt gate — that is not a defect, and
the fix is never to loosen the predicate on the machine's own say-so.

**Authorization.** The apply leg is owner-AUTHORIZED (2026-08-25, session 54 — an explicit
override of the design's dry-run-only default), and it stays an EXPLICIT act: ``apply=False``
is the default everywhere, ``--apply`` is a flag, and the ``[claims]
interval_value_norm_enabled`` km.toml gate must also be true. Every write carries
``actor='system:oi147-renorm'`` and an audit row, and
``km.reports.precision`` is actor-aware (Fable F2) so those dismissals cannot pollute the
human-precision denominator.

⚠ **FLAG-ORDERING HAZARD — read before running the apply leg.** :func:`sweep_interval_tensions`
decides "does this pair still conflict?" with the interval compare branch forced ON
(:data:`_INTERVAL_CFG`), because that is the world the T4 rewrite creates. The LIVE
contradiction engine, however, reads ``[contradiction] interval_compare_enabled``. Running the
sweep's ``--apply`` while that flag is still **false** leaves the store in a state the running
engine disagrees with: those poles still score as a conflict, so ``contradict`` re-mints the
class on its next pass over the same ``(entity, attribute)`` pairs and the machine dismissals
read as unexplained noise on a node nobody can account for.

**Intended order:**

1. ``km claims renormalize-intervals`` (dry run, then apply) — the store-side shape;
2. the T6 offline effect review on the frozen fixtures + W2 gold (D-IMPL-191);
3. the owner flips ``[contradiction] interval_compare_enabled``;
4. ``km claims sweep-interval-tensions`` (dry run, then apply).

Until step 3, **dry-run only**. The CLI prints a loud warning on ``--apply`` when the compare
flag is still dark rather than refusing — the owner authorized the leg, and there are
legitimate reasons to run the two in one maintenance window — but the order above is the one
that does not leave re-minting behind.

**Cost discipline (OI-201).** Every statement is keyed on a primary key or a bounded
``LIMIT``-driven keyset walk, inside a transaction that sets ``statement_timeout`` and a
conservative ``work_mem``. Nothing aggregates, sorts or groups a ``vector(1024)``; nothing
runs unbounded.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import text

from km.claims.compare import values_conflict
from km.claims.value_shape import (
    VALUE_SHAPE_PRIOR_KEY,
    VALUE_SHAPE_SOURCE_KEY,
    display_endpoints,
    interval_value_norm,
    is_interval,
    looks_like_range,
)

log = logging.getLogger(__name__)

__all__ = [
    "HALT_PREDICATE_SQL",
    "RENORM_ACTOR",
    "RenormDecision",
    "SweepHalted",
    "plan_renorm",
    "renormalize_intervals",
    "sweep_interval_tensions",
]

#: Every write this module makes carries it. ``precision.py`` keys its machine-dismissal
#: filter on the ``system:`` prefix, so this string is load-bearing, not decoration.
RENORM_ACTOR = "system:oi147-renorm"

#: The §4.3.3 halt predicate, as ONE expression over ``km.tensions t`` — the same bytes in
#: T0's census and T5's guard (Fable F4). ``ADJUDICATED_STATUSES`` is spelled out rather than
#: bound, because this string is also embedded in a keyset-walked SELECT.
#:
#: ⚠ The design wrote the audit arm as ``a.object_id = t.tension_id``. ``km.audit_log`` has NO
#: ``object_id`` column (0001 schema: ``id, ts, actor, action, ref``); the adjudication surface
#: writes ``ref = {"tension_id": ...}`` with a ``tension.*`` action (``km.api.tensions``), so
#: that is what this joins on. Migration 0035 indexes it.
#:
#: ⚠ The ``a.ref ? 'tension_id'`` qualifier is LOAD-BEARING. 0035 is a PARTIAL index predicated
#: on ``ref ? 'tension_id' AND action LIKE 'tension.%'``, and the planner will not use a partial
#: index unless the query's qualifiers PROVE its predicate — which ``ref ->> 'tension_id' = <x>``
#: does not (``->>`` is NULL for an absent key AND for a JSON null). Measured on km_test: without
#: it, Seq Scan even under ``enable_seqscan=off``; with it, Index Scan. Same rationale, same
#: bytes, as ``km.reports.precision._REF_HAS_TENSION_ID``.
HALT_PREDICATE_SQL = (
    "(t.visibility = 'user'"
    " OR t.dismissed_spurious = true"
    " OR t.status IN ('acknowledged','resolved','irreconcilable')"
    " OR EXISTS (SELECT 1 FROM km.audit_log a"
    "             WHERE a.ref ? 'tension_id'"
    "               AND a.ref ->> 'tension_id' = t.tension_id::text"
    "               AND a.action LIKE 'tension.%'"
    "               AND a.actor NOT LIKE 'system:%'))"
)


class SweepHalted(RuntimeError):
    """Raised by :func:`sweep_interval_tensions` in apply mode when the halt gate fires.

    Carries the ``report`` so a caller renders the SAME halt block, and exits with the SAME
    code, whether the gate fired in dry-run or under ``--apply``. A halt that means one thing
    at exit 3 and another at exit 1 is a halt an operator will eventually misread.
    """

    def __init__(self, message: str, report: SweepReport | None = None):
        super().__init__(message)
        self.report = report


# --------------------------------------------------------------------------- T4: the plan


@dataclass(frozen=True, slots=True)
class RenormDecision:
    """What the renormalization would do to ONE claim's ``value_norm``.

    ``action`` is ``"update"`` (write ``new_value_norm``) or ``"skip"`` (``reason`` says why).
    There is no third outcome: an abstention IS a skip, and a skip leaves the row untouched.
    """

    action: str
    reason: str
    new_value_norm: dict | None = None


def plan_renorm(value_norm: object, value_raw: str | None) -> RenormDecision:
    """Decide the interval rewrite for one quantity claim. Pure; never raises.

    The reasons are the census lines the owner disposes of, so they name the SPECIFIC
    abstention rather than collapsing into one bucket.
    """
    if not isinstance(value_norm, dict):
        return RenormDecision("skip", "not_a_quantity_value_norm")
    if not looks_like_range(value_raw):
        return RenormDecision("skip", "not_a_range")
    if is_interval(value_norm) or "shape" in value_norm:
        return RenormDecision("skip", "already_shaped")
    if "min" in value_norm or "max" in value_norm:
        # An extractor-native envelope is the MODEL's statement about other claims. Never
        # rewritten (hybrid_value_norm's rule); a claim may legitimately carry both shapes,
        # but this tool is not the thing that decides that.
        return RenormDecision("skip", "extractor_envelope")

    out = interval_value_norm(value_raw, value_norm)
    if out is None:
        # Split the two interesting abstentions apart for the census: a range we could not
        # PARSE (a bounds refusal) vs a range we parsed but could not put in SI (F5's
        # population — the owner asked to see what the ratio frame would have cost).
        from km.claims.value_shape import parse_display_range

        if parse_display_range(value_raw) is None:
            return RenormDecision("skip", "bounds_refusal")
        return RenormDecision("skip", "unresolvable_unit")
    return RenormDecision("update", "interval_derived", out)


# --------------------------------------------------------------------------- T4: the walk

#: Keyset walk over the PRIMARY KEY — no OFFSET (quadratic) and no ORDER BY on a wide column.
#: Deliberately unfiltered on `value_raw` shape: the range patterns are regexes with no index,
#: and `plan_renorm` is a microsecond of pure Python, so filtering in Python over an
#: index-ordered PK walk is cheaper and far more legible than a seq-scanning regex predicate.
_CLAIM_PAGE_SQL = text(
    "SELECT claim_id, value_norm, value_raw, language, entity_id"
    "  FROM km.claims"
    " WHERE value_type = 'quantity' AND claim_id > :after"
    " ORDER BY claim_id"
    " LIMIT :limit"
)

_CLAIM_UPDATE_SQL = text("UPDATE km.claims SET value_norm = CAST(:vn AS jsonb) WHERE claim_id = :c")

_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
)


def _sql_literal(value: str) -> str:
    """Single-quoted SQL literal for the revert ledger (doubled quotes, E-string free)."""
    return "'" + value.replace("'", "''") + "'"


@dataclass
class RenormReport:
    mode: str
    examined: int = 0
    by_action: dict[str, int] = field(default_factory=dict)
    by_reason: dict[str, int] = field(default_factory=dict)
    written: int = 0
    examples: list[dict] = field(default_factory=list)
    revert: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "examined": self.examined,
            "by_action": dict(self.by_action),
            "by_reason": dict(self.by_reason),
            "written": self.written,
            "examples": list(self.examples),
        }

    def _bump(self, action: str, reason: str) -> None:
        self.by_action[action] = self.by_action.get(action, 0) + 1
        key = f"{action}:{reason}"
        self.by_reason[key] = self.by_reason.get(key, 0) + 1


def renormalize_intervals(
    engine,
    *,
    apply: bool = False,
    batch: int = 2000,
    max_rows: int = 0,
    statement_timeout: str = "120s",
    work_mem: str = "16MB",
    examples: int = 6,
) -> RenormReport:
    """T4. Walk the quantity claims and (optionally) write the interval shape.

    **SUPERSEDED AT WRITE TIME from ``write-norm-v1`` (A14 / B-ii, D-IMPL-256, session 74):**
    new range claims are minted as intervals at the resolve claim-staging choke point
    (``km.claims.write_norm``); this batch cadence is kept for LEGACY stores and as the
    recorded fallback (E-smoke sitting B-ii option (a)).

    ``apply=False`` (the default) rolls every batch back and touches nothing — the census it
    prints is the whole point of a dry run, and it is what the owner disposes of before the
    apply leg is exercised.
    """
    rep = RenormReport(mode="APPLIED" if apply else "DRY RUN (nothing written)")
    after = ""
    while True:
        with engine.connect() as conn, conn.begin() as tx:
            conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
            conn.execute(text(f"SET LOCAL work_mem = '{work_mem}'"))
            if not apply:
                # `SET TRANSACTION READ ONLY`, NOT `SET LOCAL default_transaction_read_only`:
                # the `default_` GUC seeds transactions STARTED AFTER it is set, so inside an
                # already-open transaction it is a no-op — a real dry-run interlock that
                # silently interlocks nothing. This one aborts the transaction on any write.
                conn.execute(text("SET TRANSACTION READ ONLY"))
            limit = batch
            if max_rows:
                limit = min(limit, max_rows - rep.examined)
                if limit <= 0:
                    tx.rollback()
                    break
            rows = conn.execute(_CLAIM_PAGE_SQL, {"after": after, "limit": limit}).mappings().all()
            if not rows:
                tx.rollback()
                break
            after = rows[-1]["claim_id"]
            rep.examined += len(rows)
            rewritten: set = set()
            for r in rows:
                d = plan_renorm(r["value_norm"], r["value_raw"])
                rep._bump(d.action, d.reason)
                if d.action != "update" or d.new_value_norm is None:
                    continue
                if len(rep.examples) < examples:
                    rep.examples.append(
                        {
                            "claim_id": r["claim_id"],
                            "value_raw": r["value_raw"],
                            "language": r["language"],
                            "old": r["value_norm"],
                            "new": d.new_value_norm,
                        }
                    )
                rep.revert.append(
                    "UPDATE km.claims SET value_norm = "
                    + _sql_literal(json.dumps(r["value_norm"], ensure_ascii=False))
                    + "::jsonb WHERE claim_id = "
                    + _sql_literal(r["claim_id"])
                    + ";"
                )
                if apply:
                    conn.execute(
                        _CLAIM_UPDATE_SQL,
                        {
                            "vn": json.dumps(d.new_value_norm, ensure_ascii=False),
                            "c": r["claim_id"],
                        },
                    )
                    conn.execute(
                        _AUDIT_SQL,
                        {
                            "a": RENORM_ACTOR,
                            "ac": "claim.renormalize_interval",
                            "r": json.dumps(
                                {
                                    "claim_id": r["claim_id"],
                                    "value_raw": r["value_raw"],
                                    "prior_value_norm": r["value_norm"],
                                    "value_shape_source": d.new_value_norm.get(
                                        VALUE_SHAPE_SOURCE_KEY
                                    ),
                                },
                                ensure_ascii=False,
                            ),
                        },
                    )
                    rep.written += 1
                    rewritten.add(r["entity_id"])
            if apply:
                # C-7 (DESIGN-CONTRADICT-RETURN r1.2): a value a pair compares changed: its subjects are compared again
                # (km.graph.conflicts.recheck; queues nothing while the conflict plane's acts are off)
                from km.graph.conflicts import recheck

                recheck.subjects(conn, rewritten, nonce=f"renorm-{after}-{uuid.uuid4()}")
                tx.commit()
            else:
                tx.rollback()
    return rep


# --------------------------------------------------------------------------- T5: the sweep

#: Bounded keyset walk over the tension PK. `halted` rides along on every row so the census
#: and the guard read ONE expression (F4) — a second, drifting copy is exactly how the
#: "we checked" guarantee dies.
_TENSION_PAGE_SQL = text(
    "SELECT t.tension_id, t.ttype, t.status, t.pole_claims, t.impact,"
    "       t.resolution_rationale, t.updated_at,"
    f"       {HALT_PREDICATE_SQL} AS halt"
    "  FROM km.tensions t"
    " WHERE t.ttype <> 'semantic_advisory' AND t.tension_id > :after"
    # K3 lane L5: what the conflict plane settled, or retracted, is not a sweep's to dismiss
    " AND t.machine_act_id IS NULL"
    " ORDER BY t.tension_id"
    " LIMIT :limit"
)

_POLE_SQL = text(
    "SELECT c.claim_id, c.value_type, c.value_norm, c.value_raw, c.scope,"
    "       c.modality, c.polarity, a.tolerance"
    "  FROM km.claims c JOIN km.attributes a ON a.attribute_id = c.attribute_id"
    " WHERE c.claim_id = ANY(:ids)"
)

_DISMISS_SQL = text(
    "UPDATE km.tensions"
    "   SET dismissed_spurious = true,"
    "       updated_at = now(),"
    "       resolution_rationale = COALESCE(resolution_rationale, :rat)"
    " WHERE tension_id = :t AND dismissed_spurious = false"
)

_PRESERVED = (
    " Machine dismissal by " + RENORM_ACTOR + " under OI-147 — the node is PRESERVED, "
    "reversible, and carries no supersession (M30 / invariant 3)."
)

#: One rationale per DISMISSAL SUBCLASS. The dismissible set is not homogeneous, and a single
#: "both poles quote the same source range" string would be FALSE for two of the three: the
#: overlap-abstain subclass is two genuinely DIFFERENT ranges. Audit text that overclaims is
#: worse than terse audit text — a human re-adjudicating this node reads it as evidence.
_RATIONALES = {
    "same_range_flattening": (
        "OI-147: both poles state the SAME range, and it was normalized to a scalar "
        "non-deterministically — once as the span width, once as the bound. That flattening "
        "is what minted this tension; under the interval value shape the poles agree."
    )
    + _PRESERVED,
    "interval_agreement": (
        "OI-147: the poles state ranges (or a range and a point) that AGREE once compared as "
        "intervals — every endpoint within the attribute's tolerance, or the scalar pole "
        "inside the interval pole's band. The conflict was an artifact of comparing a "
        "range flattened to one scalar against another."
    )
    + _PRESERVED,
    "overlap_abstain": (
        "OI-147: the poles state DIFFERENT ranges that overlap without being equal (design "
        "§3.1, owner-ruled 2026-08-25) — usually a spec revision or a differently-scoped "
        "variant, not a contradiction. The interval comparison therefore ABSTAINS and the "
        "pair belongs on the semantic-advisory path, not a durable structured tension. This "
        "is an un-adjudicated MAYBE, not a finding that the poles agree."
    )
    + _PRESERVED,
}


def _dismissal_subclass(a_norm, b_norm, verdict: bool | None) -> str:
    """Which of the three dismissible shapes this pair is (Fix 6 — audit accuracy)."""
    if verdict is None:
        return "overlap_abstain"
    ea, eb = display_endpoints(a_norm), display_endpoints(b_norm)
    if ea is not None and eb is not None and ea == eb:
        return "same_range_flattening"
    return "interval_agreement"


def _revert_statement(entry: dict) -> str:
    """Restore the tension BYTE-EXACTLY: the dismissal flag AND the two columns
    ``_DISMISS_SQL`` also writes (``resolution_rationale`` via COALESCE, ``updated_at``).
    A ledger that restores only ``dismissed_spurious`` leaves the machine's rationale text
    and a rewritten timestamp behind on a node it claims to have left untouched.
    """
    rationale = entry.get("prior_rationale")
    updated_at = entry.get("prior_updated_at")
    return (
        "UPDATE km.tensions SET dismissed_spurious = false,"
        " resolution_rationale = "
        + ("NULL" if rationale is None else _sql_literal(str(rationale)))
        + ", updated_at = "
        + ("NULL" if updated_at is None else _sql_literal(updated_at.isoformat()) + "::timestamptz")
        + " WHERE tension_id = "
        + _sql_literal(entry["tension_id"])
        + "::uuid;"
    )


_INTERVAL_CFG = {"contradiction": {"interval_compare_enabled": True}}


@dataclass
class SweepReport:
    mode: str
    examined: int = 0
    candidates: int = 0
    halt_matches: list[dict] = field(default_factory=list)
    dismissible: list[dict] = field(default_factory=list)
    still_conflicting: int = 0
    written: int = 0
    revert: list[str] = field(default_factory=list)

    @property
    def halted(self) -> bool:
        return bool(self.halt_matches)

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "examined": self.examined,
            "candidates": self.candidates,
            "halted": self.halted,
            "halt_matches": list(self.halt_matches),
            "dismissible": list(self.dismissible),
            "still_conflicting": self.still_conflicting,
            "written": self.written,
        }


def _pole_is_range_bearing(pole: dict) -> bool:
    return pole["value_type"] == "quantity" and (
        is_interval(pole["value_norm"]) or looks_like_range(pole["value_raw"])
    )


def _prior_norm(value_norm: dict) -> dict:
    """The SCALAR ``value_norm`` an interval-shaped row replaced.

    This is what ``value_shape_prior`` is for. The sweep normally runs AFTER the T4 rewrite,
    so the rows no longer carry the shape that minted the tension — and without the prior, a
    "did the renormalization change this verdict?" question cannot be asked at all, only the
    much weaker "does it conflict now?", which would dismiss tensions this row never caused.
    """
    prior = value_norm.get(VALUE_SHAPE_PRIOR_KEY)
    if not isinstance(prior, dict):
        return value_norm
    keep = {
        k: v
        for k, v in value_norm.items()
        if k
        not in {
            "shape",
            "lo",
            "hi",
            "si_lo",
            "si_hi",
            "mag",
            "si",
            VALUE_SHAPE_SOURCE_KEY,
            VALUE_SHAPE_PRIOR_KEY,
        }
    }
    return {**keep, **prior}


def _pole_shapes(pole: dict) -> tuple[object, object]:
    """``(before, after)`` ``value_norm`` for one pole.

    Two orders of operations are both supported, deliberately: the sweep run AFTER T4 (the
    row is already an interval — ``before`` is reconstructed from the preserved prior), and
    the sweep run on an UNTOUCHED store (``after`` is derived on the fly). Either way the
    comparison is prior-scalar vs interval, which is exactly the delta OI-147 introduced.
    """
    vn = pole["value_norm"]
    if is_interval(vn):
        return _prior_norm(vn), vn
    return vn, (interval_value_norm(pole["value_raw"], vn) or vn)


def _pair_verdict(a_norm, b_norm, value_type: str, tolerance: dict | None, cfg) -> bool | None:
    """The value verdict for one pole pair. Scope/modality classification is NOT
    re-implemented here — this asks the one question the sweep needs: *do these two values
    still conflict?* (non-goal 3: no pair changes tension TYPE, and nothing is re-typed.)"""
    return values_conflict(value_type, a_norm, b_norm, tolerance or {}, cfg)


def sweep_interval_tensions(
    engine,
    *,
    apply: bool = False,
    batch: int = 500,
    max_rows: int = 0,
    statement_timeout: str = "120s",
    work_mem: str = "16MB",
) -> SweepReport:
    """T5. Re-decide the range-bearing tensions and (optionally) machine-dismiss the ones that
    no longer conflict.

    **The halt gate is absolute.** If ANY candidate matches :data:`HALT_PREDICATE_SQL` the
    sweep writes NOTHING and the matches are listed for the owner — in dry-run mode by
    returning them, in apply mode by raising :class:`SweepHalted` before the first write.
    Candidates are collected read-only in full BEFORE any write, so the gate cannot be
    outrun by a row on a later page.
    """
    rep = SweepReport(mode="APPLIED" if apply else "DRY RUN (nothing written)")

    # ---- pass 1: read-only census + halt gate over the WHOLE candidate set.
    after = "00000000-0000-0000-0000-000000000000"
    while True:
        with engine.connect() as conn, conn.begin() as tx:
            conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
            conn.execute(text(f"SET LOCAL work_mem = '{work_mem}'"))
            # Pass 1 is a census and must stay read-only even in apply mode — the writes all
            # happen in pass 2, after the halt gate has seen the WHOLE candidate set. See the
            # note in ``renormalize_intervals`` for why this is not the `default_` GUC.
            conn.execute(text("SET TRANSACTION READ ONLY"))
            limit = batch
            if max_rows:
                limit = min(limit, max_rows - rep.examined)
                if limit <= 0:
                    tx.rollback()
                    break
            rows = (
                conn.execute(_TENSION_PAGE_SQL, {"after": after, "limit": limit}).mappings().all()
            )
            if not rows:
                tx.rollback()
                break
            after = str(rows[-1]["tension_id"])
            rep.examined += len(rows)
            for t in rows:
                pole_ids = list(t["pole_claims"] or [])
                if len(pole_ids) != 2:
                    continue
                poles = conn.execute(_POLE_SQL, {"ids": pole_ids}).mappings().all()
                if len(poles) != 2:
                    continue  # a pole that no longer exists is not this tool's business
                if not any(_pole_is_range_bearing(p) for p in poles):
                    continue
                rep.candidates += 1
                entry = {
                    "tension_id": str(t["tension_id"]),
                    "ttype": t["ttype"],
                    "status": t["status"],
                    "impact": t["impact"],
                    "pole_claims": pole_ids,
                    # Captured for the revert ledger: _DISMISS_SQL writes BOTH of these, so
                    # a byte-exact reversal has to put BOTH back (Fix 5).
                    "prior_rationale": t["resolution_rationale"],
                    "prior_updated_at": t["updated_at"],
                }
                if t["halt"]:
                    rep.halt_matches.append(entry)
                    continue
                a, b = poles[0], poles[1]
                if a["value_type"] != b["value_type"]:
                    rep.still_conflicting += 1
                    continue
                before_a, after_a = _pole_shapes(a)
                before_b, after_b = _pole_shapes(b)
                tol = a["tolerance"]
                before = _pair_verdict(before_a, before_b, a["value_type"], tol, None)
                after_v = _pair_verdict(after_a, after_b, a["value_type"], tol, _INTERVAL_CFG)
                # ONLY a pair the renormalization actually FLIPPED is dismissible. A tension
                # that never depended on the range flattening is not this row's to touch.
                if before is True and after_v is not True:
                    rep.dismissible.append(
                        {
                            **entry,
                            "verdict_after": after_v,
                            "subclass": _dismissal_subclass(after_a, after_b, after_v),
                        }
                    )
                else:
                    rep.still_conflicting += 1
            tx.rollback()

    if rep.halted:
        # The gate is not a per-row skip. Candidates collected before the halting row was
        # reached are discarded too, so a caller cannot mistake a partial list for a plan.
        rep.dismissible.clear()
        rep.still_conflicting = 0
        log.warning(
            "OI-147 sweep HALTED: %d candidate tension(s) carry human adjudication history or "
            "user visibility (design §4.3.3). Nothing was written; the list is for the owner.",
            len(rep.halt_matches),
        )
        if apply:
            raise SweepHalted(
                f"{len(rep.halt_matches)} candidate tension(s) match the §4.3.3 halt predicate; "
                "refusing to write. Run the dry run and take the list to the owner.",
                rep,
            )
        return rep

    for d in rep.dismissible:
        rep.revert.append(_revert_statement(d))

    if not apply:
        return rep

    # ---- pass 2: the writes, one bounded transaction, every row PK-keyed.
    with engine.connect() as conn, conn.begin() as tx:
        conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
        conn.execute(text(f"SET LOCAL work_mem = '{work_mem}'"))
        for d in rep.dismissible:
            rationale = _RATIONALES[d["subclass"]]
            res = conn.execute(_DISMISS_SQL, {"t": d["tension_id"], "rat": rationale})
            if res.rowcount:
                conn.execute(
                    _AUDIT_SQL,
                    {
                        "a": RENORM_ACTOR,
                        "ac": "tension.dismiss_spurious",
                        "r": json.dumps(
                            {
                                "tension_id": d["tension_id"],
                                "reason": "oi147_interval_renormalization",
                                "subclass": d["subclass"],
                                "verdict_after": d["verdict_after"],
                                "rationale": rationale,
                                "prior_resolution_rationale": d["prior_rationale"],
                            },
                            ensure_ascii=False,
                            default=str,
                        ),
                    },
                )
                rep.written += 1
        tx.commit()
    return rep
