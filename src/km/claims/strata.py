"""Is a language's extraction trusted? The one FR-E2 predicate (Wave 4 Task 13; OI-42), by LANGUAGE.

Owner ruling R-147-198 (2026-12-16): "We need to get away from format/doc type based trust." The document type decides
nothing here (OI-1378, D-2975 step 2): :func:`stratum_decision` takes a language and gives ONE verdict for every fact
in it. What a verdict rests on:

* **no gate row** (the normal state; ``km.strata_gates`` is empty after every reset): :func:`default_decision`. A
  language the owner trusts by ruling is confirmed, and ``mixed`` with it once every first-class language is; so is a
  supported language (its script is built, nothing recorded against it). Unconfirmed: a language whose script is not
  built (Arabic and the like, R-147-199), a first-class language that is not trusted by ruling (nobody has measured
  it: fail-safe, OI-42), and text that names no single language (``und``, an untrusted ``mixed``).
* **recorded gate rows**: they stay keyed ``(source_type, language, stage, metric)`` and readable, and are read by ONE
  rule: each measured type gives one verdict (:func:`cell_degrading`), and the rows move the language off its default
  only when ALL its measured types agree. A passing type beside a failing one changes nothing. This is the owner's
  OI-265 (c) ("the LANGUAGE is demoted only when every measured cell of that language fails"), read in both
  directions. Only a ``human-gold`` row is read for a language trusted by ruling (its figures change nothing), for text
  that names no single language and for a script that is not built: no weaker instrument may move those for every
  document at once.

The ``html`` / ``other`` exemption of OI-42 / OI-52 and its expiry date went with the type rule it was cut out of.

The predicate is evaluated in the places that MUST agree byte-for-byte:

* :func:`km.claims.resolve._stratum_failing` stamps ``'stratum_gate'`` on a claim's ``advisory_reason`` at insert
  time (prospective half).
* :func:`km.claims.spot_check.write_gate_rows` reads each LANGUAGE's state before and after a gate write and, when it
  crossed, enqueues one ``advisory_sweep`` for every source type the language has text in (retroactive half; the
  job's payload keeps its type key, which is only how the sweep cuts its work).
* :mod:`km.claims.strata_resweep` re-stamps stored claims after the predicate itself changed.

OI-339 (session 81) makes the trust ladder OPERATIVE where a cell's rows are reduced. The filed
defect: a LIT ``fable-silver-real`` cell was degraded by a FAILED ``T1-transferred`` ``f1`` row
in the same cell, because this predicate was row-level and never consulted the ladder — so
CLAUDE.md's weakest-first order was RENDERED, not enforced.

**What was NOT the answer, recorded so nobody rebuilds it.** A "trust precedence WITHIN a
metric" rule (the option assessment's defensible middle) was built, demonstrated and then
DELETED, because it is vacuous BY SCHEMA rather than merely on today's table: the primary key
of ``km.strata_gates`` is ``(source_type, language, stage, metric)`` and the only writer
(:func:`km.claims.spot_check.write_gate_rows`) upserts on that key and REFUSES to lower a
cell's recorded trust (A4-5, monotone trust). Two rows of different trust on the same metric in
one cell therefore cannot exist, so within-metric precedence is already decided AT WRITE TIME
and no read-time rule can add anything. Only a migration that put ``trust`` into the key could
make such a lever observable.

**What the owner ruled (session 81): option (b) WITH A POOL GUARD.** A cell's
``T1-transferred`` rows are SUPERSEDED AT READ TIME — never deleted, never mutated, still
rendered — when that cell carries a LIT ``fable-silver-real`` PROMOTION row whose CELL has a
control pool of adequate breadth: the PROMOTION INSTRUMENT'S OWN per-branch FAIL floor (matched
2 / median 3 / unnamed 3 — :func:`min_pool_to_supersede`, delegating to
:func:`km.claims.silver_promote.min_control_pool_for_fail`, D-IMPL-273 ruling 16). The pool
guard is the whole point: a parity reading taken against ONE sibling is one sibling's opinion
(OI-352), and it must not be allowed to retire the only absolute-accuracy reading a cell has.
The owner's ruling said "pool >= 2"; the BUILT floor is the instrument's own FAIL floor, which
is >= 2 on every branch and is the faithful reading — a flat 2 would have cited a MATCHED-branch
number for a guard that, on a first-class target, can only ever fire on the MEDIAN branch (a
first-class matched pool is ONE sibling by construction), and would have admitted a median pool
of 2 that the instrument itself calls unpowered.

**AMENDED by owner ruling RD (session 81): the guard reads BOTH branches' pools.** *"Supersede
when EITHER the matched pool meets 2 OR the median pool meets 3 — the promotion rule stays
pinned and untouched. The retire rule asks 'is there a control pool of adequate breadth', not
'which branch did the promotion use'."* The first build read only the branch the pinned
promotion rule had SELECTED for that cell, and lane L measured what that costs: a first-class
cell's canonical posture then moves when a DIFFERENT cell is measured (a new same-``source_type``
sibling flips the promotion to the matched branch, pool 1 by construction, and the cell LOSES a
supersession it held), while ``techdoc/ru`` and ``textbook/ru`` could never clear at all.
:func:`clearing_branches` is the amended rule; the other branch's pool comes from ``evidence``
where the writer recorded it and from :func:`derive_pack_pools` on the rows that predate the
ruling. ⚠ Its consequence on the E-final table is NOT small — ``paper/en`` (``f1`` 0.16) and
``standard/ru`` supersede too, so the guard separates no cell there from unguarded option (b).
**The owner was shown that and ACCEPTED it (session 81), naming ``paper/en`` the FIRST cell to
re-check once human gold exists** — the guard is not what keeps it honest; a ``human-gold`` ``f1``
row is. The demonstration says so in those words. See
:func:`superseding_silver` and
:func:`cell_degrading`; the lever is ``[strata].t1_retire_on_silver`` (km.toml-only, default
**ON** by ruling) and ``km status``'s strata line carries its state and the superseded census.
The D-IMPL-191 offline demonstration is ``eval/reports/session-81/oi339/demonstration.md``,
computed by ``scripts/oi339/demonstrate.py`` calling THIS module's functions, never a copy.

**TRUST BY OWNER RULING (session 143, R-143-76 / R-143-77 / R-143-80; lane s143-trustrule; en and ru joined by
R-147-198, D-2975 step 1, with the ``mixed`` rollup once every first-class language is named).** A language named in
km.toml ``[strata].trusted_by_ruling`` is canonical while it has no live row (:func:`default_decision`). It is a
NO-ROW DEFAULT, not a rung of the trust ladder: the ladder orders INSTRUMENTS that wrote a row, and a ruling is not
an instrument. "Its figures are report-only" is a MECHANISM, not a discipline:
:func:`km.claims.spot_check.upsert_gate_row` refuses an extraction row below ``human-gold`` for such a language, so no
machine figure can govern it; ``human-gold`` rows still can. Consequence, stated: for these languages NO instrument can demote (more trust than a supported
language has, whose failing spot check demotes it). The code default is EMPTY (an absent key trusts nobody).

**What was NOT the answer, recorded so nobody rebuilds it: a seeded gate row.** The walk seed
(:mod:`km.evalx.strata_seed`) is an existing ROW carrier for "trust with no evidence", with crossing sweeps and a
revert for free. It cannot carry a ruling: (1) a seeded passing row is one reading among the language's rows, so it can
never make "the figures change nothing" true; (2) it sits at ``seed-unevidenced``, BELOW T1, which mis-states an owner
ruling as the weakest evidence; (3) every reset empties ``km.strata_gates``, so resolve would stamp the language from
the first document of the next ingest until someone re-seeded; (4) it puts rows that are not measurements into the table people cite.

**THE CONTRADICTION HOLD (R-143-75, R-143-81; review D-HOLD).** A fact that left advisory with its modality
unmeasured stays OUT of contradiction candidates while staying non-advisory. :func:`contradiction_hold` is the one
source of truth and :data:`CONTRADICTION_HOLD_SQL` the one fragment ``km.claims.contradict``'s three candidate
statements share. It is about CANDIDACY, not about the unconfirmed mark, and it is the one place here that still reads
the source type: R-143-81 holds the seven kinds of :data:`CLAIM_ELIGIBLE_SOURCE_TYPES` and leaves ``html``/``other``
candidates, and only the owner releases a language (R-147-287 O-1). Two arms: arm 1, those kinds of a language with a
cell whose GOVERNING rows include an r3-stamped ``T1-transferred`` ``f1`` row (the row lights the whole language, so
the whole language's kinds are held; no lever, no release path: the lane that one day registers a modality bar builds
its release with its instrument); arm 2, those kinds of a language trusted by ruling UNLESS ``[strata].contradiction_release_by_ruling`` names the language
(default empty = held; the owner lifts it per language, R-143-81), and ``mixed`` while it is canonical by ruling
until every first-class language is released (R-147-198). There is deliberately NO row-marker release: a
release path nothing mints is dead code with a forgeable key.

Keep this the single home for the rule.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import Any, NamedTuple

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.claims.prompt import live_extractor_version
from km.claims.strata_trust import Trust
from km.common import lang
from km.common.config import ConfigError, cfg_value

__all__ = [
    "BASIS_FIRST_CLASS_UNMEASURED",
    "BASIS_FRAME_LABEL",
    "BASIS_ROWS",
    "BASIS_RULING",
    "BASIS_TIER_SUPPORTED",
    "BASIS_TIER_UNSUPPORTED",
    "CLAIM_ELIGIBLE_SOURCE_TYPES",
    "CONTRADICTION_HOLD_SQL",
    "CONTRADICTION_RELEASE_KEY",
    "MIXED_LABEL",
    "EXEMPT_SOURCE_TYPES",
    "POOL_MATCHED",
    "POOL_MEDIAN",
    "POOL_UNKNOWN",
    "min_pool_to_supersede",
    "T1_RETIRE_DEFAULT",
    "T1_RETIRE_KEY",
    "TRUSTED_BY_RULING_KEY",
    "ContradictionHold",
    "GateRowView",
    "PackCellView",
    "StratumDecision",
    "branch_kind",
    "cell_degrading",
    "clearing_branches",
    "contradiction_hold",
    "contradiction_release_by_ruling",
    "default_decision",
    "derive_pack_pools",
    "governing_rows",
    "mixed_follows",
    "mixed_trusted_by_ruling",
    "pack_cells_from_payload",
    "pool_floor",
    "resolved_pools",
    "rows_from_payload",
    "ruling_census",
    "stratum_decision",
    "stratum_failing",
    "superseded_census",
    "superseding_silver",
    "t1_retire_enabled",
    "ruling_trusted_labels",
    "trusted_by_ruling",
    "validate_ruling_levers",
]

#: The evidence key the rebuilt T1 writer (OI-686 K5) stamps — ``km.common.degradations.labels
#: .T1_SUSPECT_EVIDENCE_KEY``, RESTATED here because importing that package from this module is a cycle
#: (``km.common.degradations`` imports ``probes``, which imports this module). Pinned equal by
#: ``tests/unit/claims/test_strata_ruling.py``.
T1_SUSPECT_EVIDENCE_KEY = "matcher_prereg_sha"

#: The 7 source types of the eval frame. Pinned copy of ``km.evalx.runner.CLAIM_ELIGIBLE_SOURCE_TYPES`` — importing
#: the eval harness into the resolve hot path is not worth the coupling; ``tests/unit/claims/test_strata.py`` guards
#: against drift. NOT read by :func:`stratum_decision` (R-147-198): its readers are the contradiction hold below, the
#: figure-text reason (:mod:`km.claims.figure_text`, lever off) and the eval writers.
CLAIM_ELIGIBLE_SOURCE_TYPES = frozenset(
    {"contract", "standard", "techdoc", "textbook", "paper", "email", "chat"}
)

#: The source types owner ruling O2 (D-IMPL-273) keeps out of the MEDIAN control pool of a silver promotion
#: (:func:`derive_pack_pools`, :mod:`km.claims.silver_promote`): which cells may be a CONTROL, never a trust rule.
EXEMPT_SOURCE_TYPES: frozenset[str] = frozenset({"html", "other"})


#: OI-339's lever, dotted. **km.toml-only by construction**: ``strata.`` is deliberately NOT a
#: member of ``config.ADMIN_EDITABLE_PREFIXES``, so ``is_admin_editable`` is False, the
#: thresholds editor 404s it and ``seed_config_table`` can never mint an overlay row that would
#: take governance away from km.toml (the CLAUDE.md ``effective_config`` trap). This is the
#: ``claims.write_time_si_normalize`` pattern (D-IMPL-256) and it is here for the same reason:
#: the key decides which claims are CANONICAL, which is invariant 3/5 territory, not a
#: threshold an admin PUT may move.
T1_RETIRE_KEY = "strata.t1_retire_on_silver"

#: Code default, mirrored in-module (the ``km.claims.filing`` precedent) so a stale or truncated
#: km.toml can never crash resolve. **TRUE by owner ruling (session 81)** — unlike the identity
#: levers, whose dark default exists because flipping them RE-KEYS claims, this rule only changes
#: which recorded rows a language's verdict reads; the owner asked for it ON, and km.toml carries
#: ``[strata] t1_retire_on_silver = true`` explicitly so the deployed state is readable without
#: knowing the code default.
T1_RETIRE_DEFAULT: bool = True


def min_pool_to_supersede(branch: str | None) -> int:
    """The POOL GUARD's floor for ONE silver row — **the promotion instrument's own per-branch
    FAIL floor**, never a number invented here.

    Delegates to :func:`km.claims.silver_promote.min_control_pool_for_fail`: **matched 2, median
    3, absent/unknown 3** (that function's own fail-safe — a row that cannot say which population
    its bar came from is not a row anyone can audit).

    **Why a guard at all.** The promotion bar is ``control - 0.10``
    (``silver-matched-control-v1``, D-IMPL-273) and the control may be a single matched sibling.
    A pool of 1 is ONE sibling's opinion, about a corpus whose own absolute quality is unmeasured
    — OI-352 exists because that was invisible at the terminal. Letting such a row retire a
    cell's only absolute-accuracy reading (``f1``) is the move the E-final evaluation called a
    category error, so the owner's ruling put a floor under it ("pool >= 2").

    **Why the floor is PER BRANCH and not the flat 2 the ruling's words name** (Fable re-review,
    fix round 2 — this is the faithful reading of the ruling, not a widening of it):

    * the guard only ever applies to cells carrying ``T1-transferred`` rows, i.e. the FIRST-CLASS
      (en/ru) claim-eligible cells;
    * on the MATCHED branch a first-class target's control pool is "every other powered
      first-class cell of the same ``source_type``"
      (``silver_strata_score.resolve_controls``) — with two first-class languages that is exactly
      ONE sibling, so an ``A-matched`` row in an en/ru cell carries ``control_pool_n = 1`` **by
      construction** (paper/en → paper/ru, standard/ru → standard/en on the live table);
    * so a flat 2 would in practice mean "branch B only" while *citing* a matched-branch number,
      and it would admit a MEDIAN pool of 2 — a pool the promotion instrument itself refuses to
      write a FAIL on (``MIN_CONTROL_POOL_FOR_FAIL_MEDIAN`` = 3, D-IMPL-273 ruling 16: "on a
      realistic pack that median is one cell wearing the word"). The guard would then be LOOSER
      than the instrument on the only branch it can fire on.

    Reusing the instrument's own function keeps the guard at least as strict as the ruling's
    ``>= 2`` on every branch, keeps it honest about WHICH population it is counting, and means a
    future change to ruling 16 moves both readers at once. On the live table the outcome is
    identical to a flat 2 (pools are 1, 5 and 6), which is why this is a fold and not a rebuild.
    """
    from km.claims.silver_promote import min_control_pool_for_fail

    return min_control_pool_for_fail(branch)


#: The two CONTROL POPULATIONS a parity bar can be drawn from, as KINDS rather than as the
#: promotion instrument's branch spellings (``A-matched`` / ``B-median-thin-pool`` /
#: ``B-median-empty-matched``). A row records ONE branch — the one the pinned promotion rule
#: ``silver-matched-control-v1`` selected for it — but the RETIRE rule asks a different question
#: (*"is there a control pool of adequate breadth for this cell at all?"*), so it reads BOTH.
POOL_MATCHED = "matched"
POOL_MEDIAN = "median"
#: A row that records a pool but no branch. It takes the STRICTER floor, exactly as
#: :func:`min_pool_to_supersede` does — a pool whose population is unnamed is not auditable.
POOL_UNKNOWN = "unknown"


def branch_kind(branch: str | None) -> str:
    """One of :data:`POOL_MATCHED` / :data:`POOL_MEDIAN` / :data:`POOL_UNKNOWN` for a recorded
    ``evidence.control_branch``. The branch SPELLINGS live in
    :mod:`km.claims.silver_promote` and are imported, never restated (refusal 11's argument)."""
    from km.claims.silver_promote import BRANCH_MATCHED, BRANCH_MEDIAN_EMPTY, BRANCH_MEDIAN_THIN

    if branch == BRANCH_MATCHED:
        return POOL_MATCHED
    if branch in (BRANCH_MEDIAN_THIN, BRANCH_MEDIAN_EMPTY):
        return POOL_MEDIAN
    return POOL_UNKNOWN


def pool_floor(kind: str) -> int:
    """The floor a pool of that KIND must clear — matched 2, median 3, unknown 3 — read from
    :func:`min_pool_to_supersede` (hence from the promotion instrument) for each kind's
    representative branch, so the two readers still cannot drift."""
    from km.claims.silver_promote import BRANCH_MATCHED, BRANCH_MEDIAN_EMPTY

    if kind == POOL_MATCHED:
        return min_pool_to_supersede(BRANCH_MATCHED)
    if kind == POOL_MEDIAN:
        return min_pool_to_supersede(BRANCH_MEDIAN_EMPTY)
    return min_pool_to_supersede(None)


def resolved_pools(row: GateRowView) -> dict[str, int]:
    """Every control pool this row's cell is known to have, by KIND.

    Precedence, and each step is load-bearing:

    1. the row's OWN branch takes its recorded ``control_pool_n`` — that number is what the
       promotion instrument actually counted, and it is authoritative for that population;
    2. the OTHER branch takes ``evidence.matched_pool_n`` / ``evidence.median_pool_n`` when the
       writer persisted them (:data:`km.claims.silver_promote._EVIDENCE_PASSTHROUGH`, extended
       for the owner's either-branch ruling), or the value
       :func:`derive_pack_pools` derived from the pack's own recorded rows for the 14 tranche-1
       rows that predate those keys.

    A kind that is not known at all is simply ABSENT from the mapping — never zero-filled with a
    guess, so "unknown" and "empty" stay distinguishable to :func:`clearing_branches`.
    """
    out: dict[str, int] = {}
    own = branch_kind(row.control_branch)
    if isinstance(row.control_pool_n, int):
        out[own] = row.control_pool_n
    for kind, value in ((POOL_MATCHED, row.matched_pool_n), (POOL_MEDIAN, row.median_pool_n)):
        if isinstance(value, int) and kind not in out:
            out[kind] = value
    return out


def clearing_branches(row: GateRowView) -> tuple[str, ...]:
    """Which of this row's control pools clear their own floor — the OWNER'S EITHER-BRANCH RULING
    (session 81, ruling RD), as a pure function of one row.

    *"The READ-TIME retire rule considers BOTH branches' pools — supersede when EITHER the
    matched pool meets 2 OR the median pool meets 3 — the promotion rule stays pinned and
    untouched. The retire rule asks 'is there a control pool of adequate breadth', not 'which
    branch did the promotion use'."*

    Why the ruling was needed (lane L's tranche-2 measurement): the pinned promotion rule picks
    ONE branch per cell, and it picks MATCHED whenever a powered same-``source_type`` sibling
    exists in the pack. For a FIRST-CLASS target that pool is ONE sibling by construction (two
    first-class languages), so under the own-branch-only rule ``techdoc/ru`` and ``textbook/ru``
    could never clear — AND the moment tranche 2 gave them rows, ``techdoc/en`` and
    ``textbook/en`` would have FLIPPED to the matched branch and LOST a supersession they hold
    today. A retire rule whose verdict on a cell moves because a DIFFERENT cell was measured is
    not reading a property of the cell.

    Returns the kinds in sorted order, so a renderer's marker is deterministic.
    """
    return tuple(k for k, n in sorted(resolved_pools(row).items()) if n >= pool_floor(k))


@lru_cache(maxsize=1)
def _loaded_toml() -> dict:
    """The process's km.toml, loaded once — the :mod:`km.common.lang` pattern. Consumers with
    no cfg in hand (``resolve``'s stratum cache, ``spot_check``, the seed) get the DEPLOYED
    value, and a toml change reaches them at the standing worker restart like every other key."""
    from km.common.config import load_config

    return load_config().toml


def t1_retire_enabled(cfg: dict | None = None) -> bool:
    """Is the owner's option-(b)-with-a-pool-guard rule in force? (default :data:`T1_RETIRE_DEFAULT`)

    Read the RAW toml, never ``effective_config`` — see :data:`T1_RETIRE_KEY`.

    **Fail-loud on a mistyped value** (review NOTE 8): ``t1_retire_on_silver = "false"`` is a
    string and ``bool("false")`` is True — a typo that silently inverts a canonical-posture lever
    is exactly the silent degradation this project refuses. A non-boolean raises.
    """
    if cfg is None:
        cfg = _loaded_toml()
    value = cfg_value(cfg, T1_RETIRE_KEY, T1_RETIRE_DEFAULT)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{T1_RETIRE_KEY} must be a TOML boolean, got {value!r} ({type(value).__name__}): a "
            "quoted 'false' is truthy and would silently leave the lever ON"
        )
    return value


#: R-143-76 / R-143-77 / R-143-80 — the languages the owner TRUSTS BY RULING (module docstring). **km.toml-only by
#: construction**, like :data:`T1_RETIRE_KEY`: ``strata.`` is not an admin-editable prefix. Code default EMPTY: an
#: absent or truncated key trusts nobody (fail safe). Changing it = an owner ruling row + km.toml + the full restart +
#: ``km strata resweep`` (CLM.18).
TRUSTED_BY_RULING_KEY = "strata.trusted_by_ruling"

#: R-143-81 — the languages (a SUBSET of :data:`TRUSTED_BY_RULING_KEY`) whose facts in the seven claim-eligible
#: kinds the owner has RELEASED into contradiction detection. Default EMPTY = every ruling-trusted language is held
#: (fail closed). km.toml-only, same reader, same restart.
CONTRADICTION_RELEASE_KEY = "strata.contradiction_release_by_ruling"


def _ruling_codes(cfg: dict, key: str) -> tuple[str, ...]:
    """The raw list under ``key`` — a TOML list of distinct strings, or REFUSE. A bare string (``"fa"``) would
    iterate as letters and a duplicate hides a typo; both raise."""
    value = cfg_value(cfg, key, [])
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ConfigError(
            f'{key} must be a TOML list of language codes (e.g. ["fa"]), got {value!r} '
            f"({type(value).__name__}): fix km.toml and restart"
        )
    if len(set(value)) != len(value):
        raise ConfigError(f"{key} names a language twice: {value!r}")
    return tuple(value)


def trusted_by_ruling(cfg: dict | None = None) -> frozenset[str]:
    """The languages the owner trusts by ruling (default: none). Read from the RAW toml.

    STRICT, because the key decides which facts are CANONICAL: every member must be a known language code AND a
    member of ``[languages].first_class`` — the rulings are about first-class languages whose facts would otherwise
    wait for a gate row; a code outside it (a typo, a supported language, ``und``/``mixed``) raises
    :class:`ConfigError` rather than silently trusting or un-trusting anything.
    """
    if cfg is None:
        cfg = _loaded_toml()
    codes = _ruling_codes(cfg, TRUSTED_BY_RULING_KEY)
    first = lang.first_class(cfg)
    bad = sorted(c for c in codes if c not in lang.KNOWN or c not in first)
    if bad:
        raise ConfigError(
            f"{TRUSTED_BY_RULING_KEY} names {bad}: every member must be a known language code that is in "
            f"[languages].first_class {sorted(first)} (trust by ruling is an owner act about a first-class language)"
        )
    return frozenset(codes)


def contradiction_release_by_ruling(cfg: dict | None = None) -> frozenset[str]:
    """The ruling-trusted languages RELEASED into contradiction detection (default: none — all held).

    Every member must be in :func:`trusted_by_ruling`: a release for a language that is not trusted by ruling means
    nothing and would hide a mistyped lever, so it raises.
    """
    if cfg is None:
        cfg = _loaded_toml()
    codes = _ruling_codes(cfg, CONTRADICTION_RELEASE_KEY)
    trusted = trusted_by_ruling(cfg)
    bad = sorted(c for c in codes if c not in trusted)
    if bad:
        raise ConfigError(
            f"{CONTRADICTION_RELEASE_KEY} names {bad}, not in {TRUSTED_BY_RULING_KEY} {sorted(trusted)}: only a "
            "language trusted by ruling can be released into contradiction detection"
        )
    return frozenset(codes)


def validate_ruling_levers(cfg: dict | None = None) -> tuple[frozenset[str], frozenset[str]]:
    """Read BOTH ruling levers (raising :class:`ConfigError` on a bad value) and return ``(trusted, released)``.

    The START-UP check (review m5): ``km worker`` and km-api call it before anything claims a job, so a bad list
    fails the restart instead of every resolve job mid-drain."""
    if cfg is None:
        cfg = _loaded_toml()
    return trusted_by_ruling(cfg), contradiction_release_by_ruling(cfg)


#: The ROLLUP frame label (a chunk whose first-class votes are split; ``km.ingest.langdetect._rollup``).
MIXED_LABEL = "mixed"


def mixed_follows(codes: frozenset[str], cfg: dict | None = None) -> bool:
    """Does the ``mixed`` rollup stand with ``codes`` (owner ruling R-147-198, D-2975 step 1)?

    ``mixed`` is decided over the FIRST-CLASS votes alone (``km.ingest.langdetect._rollup``,
    ``km.ingest.chunk._span_language``): the plurality winner and the runner-up among the first-class codes are both
    first-class. The label does not say WHICH first-class languages one mixed chunk rolls up, so it carries a status
    (trusted, released) only when EVERY first-class language carries it. LIMIT, stated: the verdict is per label, so a
    minority vote of a language that is not first-class inside a mixed chunk (``en`` 8, ``ru`` 2, ``ar`` 7 is
    ``mixed``) is not seen here."""
    first = lang.first_class(cfg)
    return bool(first) and first <= frozenset(codes)


def mixed_trusted_by_ruling(cfg: dict | None = None) -> bool:
    """Is ``mixed`` canonical by owner ruling: is every first-class language in ``[strata].trusted_by_ruling``?
    (R-147-198: "mixed-language text too"; a bad lever value raises, as :func:`trusted_by_ruling` does.)"""
    if cfg is None:
        cfg = _loaded_toml()
    return mixed_follows(trusted_by_ruling(cfg), cfg)


def ruling_trusted_labels(cfg: dict | None = None) -> frozenset[str]:
    """The language LABELS canonical by owner ruling: the lever's languages, plus ``mixed`` when
    :func:`mixed_trusted_by_ruling`. What the writers' report-only refusal and the ruling census read."""
    if cfg is None:
        cfg = _loaded_toml()
    trusted = trusted_by_ruling(cfg)
    return trusted | {MIXED_LABEL} if mixed_follows(trusted, cfg) else trusted


class GateRowView(NamedTuple):
    """The facts about ONE live ``km.strata_gates`` row that the cell verdict reads.

    ``degrading`` already folds the OI-182 margin guard (``NOT passing OR marginal``): a row that
    PASSED but cleared its bar by less than :data:`km.claims.strata_margin.MARGIN` is not
    evidence, so it degrades whichever rule is in force — and, symmetrically, a ``lit-marginal``
    silver row is not LIT and therefore supersedes nothing.

    ``control_pool_n`` is the row's recorded ``evidence.control_pool_n``: how many control cells a
    ``fable-silver-real`` PROMOTION took its parity against. ``control_branch`` is which
    population that pool was drawn from (``A-matched`` = same-``source_type`` siblings,
    ``B-median-*`` = the first-class median across other source types) — the two are only
    meaningful together, because the instrument's power floor differs by branch
    (:func:`min_pool_to_supersede`). Both are ``None`` on every other instrument, including the
    ``spot_check_%`` DEMOTION rows, which record no control pool — so a spot-check row can never
    clear the pool guard, which is correct: it is a different instrument making a different
    comparison, and an absent branch takes the stricter floor anyway.

    ``matched_pool_n`` / ``median_pool_n`` are the sizes of BOTH control populations for this
    row's cell on this row's pack — the owner's either-branch ruling (session 81, ruling RD)
    reads both, while the promotion instrument records only the one it USED. They come either
    from ``evidence`` (rows written after the ruling) or from :func:`derive_pack_pools` (the 14
    tranche-1 rows, whose packs' cell sets are recoverable from the rows themselves). ``None``
    means "not known", never "zero": see :func:`resolved_pools`.

    ``r3_stamped`` — the row's ``evidence`` carries the rebuilt T1 writer's key
    (:data:`km.common.degradations.labels.T1_SUSPECT_EVIDENCE_KEY`): it is a GOVERNING-instrument row of OI-686 K5,
    not a suspect exact-scorer one. Read only by :func:`contradiction_hold` (arm 1); the cell verdict never reads it.
    """

    metric: str
    trust: str
    degrading: bool
    control_pool_n: int | None = None
    control_branch: str | None = None
    matched_pool_n: int | None = None
    median_pool_n: int | None = None
    r3_stamped: bool = False


def superseding_silver(rows: Iterable[GateRowView]) -> GateRowView | None:
    """The LIT ``fable-silver-real`` row that supersedes this cell's ``T1-transferred`` rows, if
    any — the strongest-pooled one, so the census and the renderer name the same row.

    Three conditions, each load-bearing:

    * trust is ``fable-silver-real``. A ``human-gold`` row needs no such rule: it wins on its own
      metric at write time (the monotone-trust upsert).
    * the row is **LIT**, i.e. ``not degrading`` — a FAILED silver row, or a ``lit-marginal`` one,
      is not evidence and retires nothing.
    * **EITHER** of its cell's control pools clears that pool's own floor —
      :func:`clearing_branches`, the owner's ruling RD: matched >= 2 OR median >= 3, with an
      unnamed-branch pool taking the stricter 3. An ABSENT pool counts as ZERO (the
      ``silver_promote`` convention, D-IMPL-273): a promotion that cannot say what it was
      compared against does not get to retire anything, and a ``spot_check_%`` row — a different
      instrument, no control pool at all — can never clear.

    ⚠ **What ruling RD changed, and what it did not.** The FIRST build of this rule read only the
    branch the promotion USED, which made a first-class cell's verdict depend on whether a
    sibling cell happened to be measured in the same pack (a matched pool is ONE sibling by
    construction at two first-class languages). The ruling moved the question to the CELL —
    *"does a control pool of adequate breadth exist for it"* — and left the pinned promotion rule
    ``silver-matched-control-v1`` untouched. The consequence on the E-final table is NOT small
    and is stated in ``eval/reports/session-81/oi339/demonstration.md``: ``paper/en`` and
    ``standard/ru``, LIT on a MATCHED pool of 1 but sitting in a pack whose median pool is 5,
    now supersede as well — so on that table the pool guard no longer separates any cell from
    unguarded option (b). Read the demonstration before citing this rule.
    """
    best: GateRowView | None = None
    best_key: tuple[int, int, str] | None = None
    for row in rows:
        if row.trust != Trust.SILVER_REAL or row.degrading:
            continue
        cleared = clearing_branches(row)
        if not cleared:
            continue
        pools = resolved_pools(row)
        # Rank by the WIDEST pool that actually cleared, so the census and the renderer name the
        # same row; `control_pool_n` and the metric break ties TOTALLY (never dict order).
        key = (max(pools[k] for k in cleared), row.control_pool_n or 0, row.metric)
        if best_key is None or key > best_key:
            best, best_key = row, key
    return best


def governing_rows(
    rows: Iterable[GateRowView], *, t1_retire: bool
) -> tuple[list[GateRowView], list[GateRowView]]:
    """Split a cell's live rows into ``(governing, superseded)``.

    Superseding is a READ-TIME act: nothing is deleted and nothing is mutated, the rows stay in
    ``km.strata_gates`` and ``km strata show`` still renders them, marked
    ``superseded-by-silver``. That is the difference between the owner's ruling and the option
    (b) the E-final evaluation described as "retiring the record" — the record survives; only its
    authority over the cell's verdict does not.

    The split never empties ``governing``: the superseding silver row is itself governing.
    """
    rows = list(rows)
    if not t1_retire or superseding_silver(rows) is None:
        return rows, []
    governing = [r for r in rows if r.trust != Trust.T1]
    superseded = [r for r in rows if r.trust == Trust.T1]
    return (governing, superseded) if governing else (rows, [])


def cell_degrading(rows: Iterable[GateRowView], *, t1_retire: bool) -> bool:
    """Reduce a cell's live gate rows to ONE verdict. The single home of the OI-339 rule.

    ``t1_retire=False`` — the pre-OI-339 rule, unchanged since M2/M20: ANY degrading row degrades
    the cell. This is what made a FAILED ``T1-transferred`` ``f1`` row degrade a cell whose
    ``fable-silver-real`` rows were lit (OI-339 as filed): the predicate was row-level and
    trust-blind, so CLAUDE.md's ladder was RENDERED, never enforced.

    ``t1_retire=True`` — **the owner's ruling (session 81): option (b) with a pool guard, as
    AMENDED by ruling RD.** The cell's ``T1-transferred`` rows are superseded (see
    :func:`governing_rows`) when a LIT ``fable-silver-real`` row is present whose CELL has a
    control pool clearing the promotion instrument's own FAIL floor on EITHER branch — matched
    >= 2 or median >= 3 (:func:`clearing_branches`); the verdict is then any-row-fails over what
    governs.

    ⚠ What this rule is NOT. It does not let trust cross a metric boundary case by case — it
    retires a whole INSTRUMENT's readings for a cell on the strength of a better-instrumented,
    adequately-pooled reading OF THAT CELL. A *within-metric* precedence rule was built and then
    deleted as vacuous by schema (see the module docstring). And a silver row whose cell clears
    NEITHER floor still retires nothing — as does one that FAILED, or that is ``lit-marginal``.
    ⚠ Under ruling RD paper/en (``f1`` 0.16, promoted on a MATCHED pool of 1) IS superseded, by
    its cell's MEDIAN pool of 5: ``eval/reports/session-81/oi339/demonstration.md`` is the
    D-IMPL-191 showing, computed by this function, and its Reading paragraph 1 states that the
    guard therefore separates no cell on that table from unguarded option (b). The owner ACCEPTED
    that outcome (session 81) and named paper/en the first cell to re-check under human gold.

    An empty iterable returns False; "no rows at all" is the UNMEASURED state, which :func:`default_decision` decides.
    """
    governing, _ = governing_rows(rows, t1_retire=t1_retire)
    return any(r.degrading for r in governing)


class PackCellView(NamedTuple):
    """One promoted CELL of one scored pack, as recorded on its own gate row: which cell it is,
    which pack it was scored on, and the member cells of the control pool the promotion used."""

    source_type: str
    language: str
    pack: str | None
    pool_cells: tuple[str, ...]


def pack_cells_from_payload(payload: Sequence[dict] | None) -> list[PackCellView]:
    """:data:`_CENSUS_SQL`'s pack columns → :class:`PackCellView`."""
    out: list[PackCellView] = []
    for r in payload or []:
        cells = r.get("pool_cells")
        out.append(
            PackCellView(
                source_type=str(r["source_type"]),
                language=str(r["language"]),
                pack=r["pack"] if isinstance(r.get("pack"), str) else None,
                pool_cells=tuple(c for c in (cells or []) if isinstance(c, str)),
            )
        )
    return out


def derive_pack_pools(entries: Iterable[PackCellView]) -> dict[tuple[str, str], tuple[int, int]]:
    """Both control-pool SIZES per cell, derived from one pack's own recorded rows.

    **Why a derivation exists at all** (owner ruling RD, deliverable (b)). The writer persists
    ``control_pool_n`` for the branch the promotion USED and nothing about the other branch, so
    the 14 rows written at E-final cannot answer the either-branch question from their own
    ``evidence`` alone. Rows written from now on can (``matched_pool_n`` / ``median_pool_n``
    joined ``_EVIDENCE_PASSTHROUGH``); this function is what makes the RULE readable on the rows
    that already exist, with **no migration** and no backfill — jsonb already carries everything
    it needs.

    **The derivation, and why it is exact rather than a guess.** Both pools are functions of ONE
    set: the pack's POWERED FIRST-CLASS cells (``silver_strata_score.resolve_controls``'s
    ``powered_fc``) —

    * matched pool of ``k`` = the powered first-class cells of ``k``'s own ``source_type``, minus
      ``k``;
    * median pool of ``k`` = the powered first-class cells whose ``source_type`` is NOT exempt
      (ruling O2), minus ``k``.

    and that set is recoverable from the rows of the pack, because every one of its members is
    either (i) a member of some median-branch row's ``control_pool`` — a median pool is exactly
    that set minus its own target — or (ii) a member of a matched pool, or (iii) the TARGET of a
    promotion row, which by refusal 1 was powered on both denominators and by refusal 9 carries
    both metrics. A target is admitted only when its language is first-class, because a
    supported-language target (``html/de``) is a legitimate target that was never in
    ``powered_fc``.

    **Fail-safe by construction.** Every cell this reconstruction admits WAS powered and
    first-class, so the counts can never be too HIGH; a pack whose rows omit a member (no median
    row was written, say) yields a LOWER bound, which can only withhold a supersession. Grouping
    is per pack (``evidence.pack_sha256``) because a control pool is only ever "one pack, one
    matcher, one extractor"; a cell appearing under two packs takes the SMALLER pair, the same
    fail-safe direction.
    """
    from km.common.lang import first_class

    fc = set(first_class())
    by_pack: dict[str, list[PackCellView]] = {}
    for e in entries:
        if e.pack is None:
            # REFUSE to derive without a pack identity (review F6). Grouping pack-less rows
            # together is the one route by which this function could OVER-count: two rows from
            # DIFFERENT packs would pool each other's cells and hand a cell a breadth its own
            # pack never had. The shipped writer always stamps `evidence.pack_sha256`
            # (`write_silver_gate_rows`), so this withholds nothing today — and withholding is
            # the fail-safe direction anyway.
            continue
        by_pack.setdefault(e.pack, []).append(e)

    out: dict[tuple[str, str], tuple[int, int]] = {}
    for pack_entries in by_pack.values():
        universe: set[str] = set()
        for e in pack_entries:
            if e.language in fc:
                universe.add(f"{e.source_type}/{e.language}")
            universe.update(e.pool_cells)
        median_universe = {c for c in universe if c.split("/", 1)[0] not in EXEMPT_SOURCE_TYPES}
        for e in pack_entries:
            key = f"{e.source_type}/{e.language}"
            matched = sum(1 for c in universe if c != key and c.split("/", 1)[0] == e.source_type)
            median = sum(1 for c in median_universe if c != key)
            cell = (e.source_type, e.language)
            previous = out.get(cell)
            pair = (matched, median)
            out[cell] = (
                pair if previous is None else (min(previous[0], matched), min(previous[1], median))
            )
    return out


#: The metric prefix the PROMOTION instrument writes. ``fable-silver-real`` is a TRUST, not an
#: instrument: the ``spot_check_%`` DEMOTION rows carry the same trust and record NO control pool
#: at all (``html/de`` is exactly that shape on the live table). A derived pool must never attach
#: to one — it would make a demotion row a superseding candidate the day a supported-language cell
#: is also PROMOTED, which is a false invariant even while no verdict moves (review F5).
_PROMOTION_METRIC_PREFIX = "silver_"


def _carries_a_control_pool(row: dict) -> bool:
    """Is this payload row one the PROMOTION instrument wrote? Both conditions, not just trust."""
    return row.get("trust") == Trust.SILVER_REAL and str(row.get("metric", "")).startswith(
        _PROMOTION_METRIC_PREFIX
    )


def rows_from_payload(
    payload: Sequence[dict] | None, *, pools: tuple[int | None, int | None] | None = None
) -> list[GateRowView]:
    """:data:`_CENSUS_SQL`'s rows → :class:`GateRowView`. ONE place, so the SQL's key
    spelling and the rule's field names cannot drift apart.

    ``pools`` is this cell's ``(matched, median)`` pair from :func:`derive_pack_pools`, used ONLY
    where the row's own ``evidence`` does not carry the key — a recorded number always beats a
    derived one — and ONLY on a row of the instrument that HAS a control pool
    (:func:`_carries_a_control_pool`, review F5).
    """
    derived_matched, derived_median = pools if pools is not None else (None, None)

    def _int(value: object) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    return [
        GateRowView(
            metric=r["metric"],
            trust=r["trust"],
            degrading=bool(r["degrading"]),
            control_pool_n=_int(r.get("pool")),
            control_branch=r["branch"] if isinstance(r.get("branch"), str) else None,
            matched_pool_n=(
                _int(r.get("matched_pool"))
                if _int(r.get("matched_pool")) is not None
                else (derived_matched if _carries_a_control_pool(r) else None)
            ),
            median_pool_n=(
                _int(r.get("median_pool"))
                if _int(r.get("median_pool")) is not None
                else (derived_median if _carries_a_control_pool(r) else None)
            ),
            r3_stamped=r.get("r3") is True,
        )
        for r in (payload or [])
    ]


#: Every LIVE extraction row, the ONE read behind the verdict, the retire census and the hold, so no rendered number can
#: drift from the behaviour it describes. No WHERE on the key: one scan of a table of tens of rows.
#:
#: STALENESS (rulings R-3, A4-2; OI-375). A ``silver_%`` or ``spot_check%`` row measures ONE extractor: its
#: ``eval_run_id`` carries the version it was measured under, and a row that does not carry the LIVE one
#: (:func:`km.claims.prompt.live_extractor_version`) reads as ABSENT, never as passing. Staleness can only REMOVE a
#: reading. The version is matched as a COLON-DELIMITED FIELD (``v1.3`` must not match ``v1.30``), and the filter is
#: scoped BY METRIC because only those two writers stamp a version: phrased over every row it would retire the whole T1
#: table on the first version bump. ``tests/unit/claims/test_strata_staleness_by_metric.py`` pins both directions.
#:
#: MARGIN (OI-182): ``degrading`` is ``NOT passing OR marginal``: a row that cleared its bar by less than 0.01 is
#: recorded but is not evidence (:mod:`km.claims.strata_margin`).
_CENSUS_SQL = text(
    "SELECT source_type::text AS source_type, language, metric, trust,"
    "       (NOT passing OR marginal) AS degrading,"
    f"       (evidence ? '{T1_SUSPECT_EVIDENCE_KEY}') AS r3,"
    "       evidence -> 'control_pool_n' AS pool, evidence -> 'control_branch' AS branch,"
    "       evidence -> 'matched_pool_n' AS matched_pool,"
    "       evidence -> 'median_pool_n' AS median_pool,"
    "       evidence -> 'pack_sha256' AS pack,"
    "       jsonb_path_query_array("
    "           coalesce(evidence -> 'control_pool', '[]'::jsonb), '$[*].cell') AS pool_cells"
    "  FROM km.strata_gates WHERE stage = 'extraction'"
    r"   AND ((metric NOT LIKE 'silver\_%' AND metric NOT LIKE 'spot\_check%')"
    "        OR (eval_run_id IS NOT NULL"
    "            AND eval_run_id LIKE '%:' || :extractor_version || ':%'))"
)


def _census_cells(conn: Connection) -> dict[tuple[str, str], list[GateRowView]]:
    """Every extraction cell's live rows as :class:`GateRowView` — ONE scan of ``km.strata_gates``
    (:data:`_CENSUS_SQL`), the pools derived per pack. Shared by :func:`stratum_decision`,
    :func:`superseded_census` and :func:`contradiction_hold`, so the three reduce the SAME rows."""
    raw: dict[tuple[str, str], list[dict]] = {}
    pack_entries: list[PackCellView] = []
    for r in conn.execute(_CENSUS_SQL, {"extractor_version": live_extractor_version()}).mappings():
        raw.setdefault((r["source_type"], r["language"]), []).append(dict(r))
        if _carries_a_control_pool(dict(r)):
            pack_entries += pack_cells_from_payload([dict(r)])
    derived = derive_pack_pools(pack_entries)
    return {
        cell: rows_from_payload(payload, pools=derived.get(cell)) for cell, payload in raw.items()
    }


def superseded_census(conn: Connection, *, t1_retire: bool | None = None) -> dict[str, Any]:
    """How many gate rows / cells the retire rule currently supersedes — ``km status``'s carrier.

    A canonical-posture lever with no carrier is a silent degradation (the owner's core value;
    the review's MINOR 2). Returns ``{"enabled", "rows", "degrading_rows", "cells", "by_cell"}``,
    where ``by_cell`` maps ``"source_type/language"`` to the number of superseded rows for the
    operator who wants to know WHICH cell moved. With the lever OFF the counts are zero by
    construction — the line still renders, because "OFF" is the fact worth carrying.

    ⚠ ``rows`` and ``degrading_rows`` are DIFFERENT numbers and the difference is the whole point
    of the second one (re-review fix round 2, NEW-1). :func:`governing_rows` retires the whole T1
    INSTRUMENT for a superseded cell, **passing rows included** — so ``rows`` (4 on the live
    table) is not the number an operator may subtract from a ``count(*) FILTER (WHERE NOT
    passing)`` row tally. ``degrading_rows`` (3 there: ``techdoc/en`` ``f1`` + ``modality_accuracy``
    and ``textbook/en`` ``f1``, while ``textbook/en`` ``modality_accuracy`` PASSES) is the
    intersection, and it is the only one that belongs beside such a tally. A clause meant to stop
    a mis-addition must not itself hand over a wrong number.
    """
    if t1_retire is None:
        t1_retire = t1_retire_enabled()
    cells = _census_cells(conn)
    by_cell: dict[str, int] = {}
    by_cell_pools: dict[str, dict[str, Any]] = {}
    degrading_rows = 0
    for (st, lg), rows in cells.items():
        _, superseded = governing_rows(rows, t1_retire=t1_retire)
        if superseded:
            key = f"{st}/{lg}"
            by_cell[key] = len(superseded)
            degrading_rows += sum(1 for r in superseded if r.degrading)
            winner = superseding_silver(rows)
            # WHICH population cleared, carried beside the count: under ruling RD the answer is
            # no longer "the branch the promotion used", so a marker that did not say it would
            # be unreadable at the terminal (OI-352's lesson, one level up).
            by_cell_pools[key] = {
                "pools": dict(sorted(resolved_pools(winner).items())) if winner else {},
                "cleared": list(clearing_branches(winner)) if winner else [],
            }
    return {
        "enabled": bool(t1_retire),
        "rows": sum(by_cell.values()),
        "degrading_rows": degrading_rows,
        "cells": len(by_cell),
        "by_cell": dict(sorted(by_cell.items())),
        "by_cell_pools": dict(sorted(by_cell_pools.items())),
    }


#: WHY a language reads as it does — :attr:`StratumDecision.basis`.
BASIS_ROWS = "rows"  # its recorded rows agree and govern
BASIS_FRAME_LABEL = "frame_label"  # und / an untrusted mixed: names no single language
BASIS_RULING = "ruling"  # trusted by owner ruling
BASIS_TIER_UNSUPPORTED = "tier_unsupported"  # its script is not built
BASIS_TIER_SUPPORTED = "tier_supported"
BASIS_FIRST_CLASS_UNMEASURED = "first_class_unmeasured"  # first-class, not trusted by ruling

#: The defaults only a ``human-gold`` row may move: the owner has ruled, or there is no one language, or no built
#: script, that a weaker instrument could have measured.
_HUMAN_GOLD_ONLY = frozenset({BASIS_RULING, BASIS_FRAME_LABEL, BASIS_TIER_UNSUPPORTED})


class StratumDecision(NamedTuple):
    """One language's verdict AND its reason. ``failing`` is exactly :func:`stratum_failing`'s answer; ``basis`` says
    what gave it; ``governing`` are the rows the verdict read (empty unless ``basis == BASIS_ROWS``)."""

    failing: bool
    basis: str
    governing: tuple[GateRowView, ...] = ()


def default_decision(language: str) -> StratumDecision:
    """The verdict of a language with no recorded row (module docstring). Reads km.toml only; a bad ruling lever
    raises, never reads as "nobody trusted"."""
    code = str(language)
    if code in ruling_trusted_labels():
        return StratumDecision(False, BASIS_RULING)
    if code in ("und", MIXED_LABEL):
        return StratumDecision(True, BASIS_FRAME_LABEL)
    tier = lang.tier_of(code)
    if tier is lang.Tier.UNSUPPORTED:
        return StratumDecision(True, BASIS_TIER_UNSUPPORTED)
    if tier is lang.Tier.SUPPORTED:
        return StratumDecision(False, BASIS_TIER_SUPPORTED)
    return StratumDecision(True, BASIS_FIRST_CLASS_UNMEASURED)


def stratum_failing(conn: Connection, language: str, *, t1_retire: bool | None = None) -> bool:
    """True iff the language's extraction is degraded — :func:`stratum_decision`'s ``failing``. What every caller uses
    (resolve's stamp, the gate writers' crossing, the seed, relabel)."""
    return stratum_decision(conn, language, t1_retire=t1_retire).failing


def stratum_decision(
    conn: Connection, language: str, *, t1_retire: bool | None = None
) -> StratumDecision:
    """Is the language's extraction degraded, and on what basis? One answer for every document type (R-147-198).

    The language's live rows, one verdict per measured type (:func:`cell_degrading`'s rule, OI-339's lever included),
    move it off :func:`default_decision` only when they ALL agree; otherwise, and with no row, the default stands.
    ``t1_retire`` overrides the deployed lever for tests and the offline demonstration; production passes nothing."""
    from km.common.db import allowlist_read

    default = default_decision(language)
    # PUS-P2-H1: km.strata_gates is corpus-global; on the personal plane it is read from the corpus database
    # (allowlist_read), never from the personal store.
    with allowlist_read(conn) as gates:
        cells = [
            rows for (_st, code), rows in _census_cells(gates).items() if code == str(language)
        ]
    if default.basis in _HUMAN_GOLD_ONLY:
        cells = [[r for r in rows if r.trust == Trust.HUMAN_GOLD] for rows in cells]
        cells = [rows for rows in cells if rows]
    if not cells:
        return default
    if t1_retire is None:
        t1_retire = t1_retire_enabled()
    governing = [governing_rows(rows, t1_retire=t1_retire)[0] for rows in cells]
    verdicts = {any(r.degrading for r in rows) for rows in governing}
    if len(verdicts) > 1:
        return default
    return StratumDecision(verdicts.pop(), BASIS_ROWS, tuple(r for rows in governing for r in rows))


# --------------------------------------------------------------------------- the contradiction hold


class ContradictionHold(NamedTuple):
    """Which facts are HELD OUT of contradiction candidates while non-advisory (module docstring).

    ``kinds`` — the claim-eligible source types (the hold never reaches ``html``/``other``); ``languages`` — arm 2,
    the ruling-trusted languages NOT released; ``cells`` — arm 1, ``"source_type/language"`` keys: every kind of a
    language one of whose cells is governed by an r3-stamped T1 ``f1`` row (the row lights the whole language).
    :meth:`params` are the binds of :data:`CONTRADICTION_HOLD_SQL`;
    :meth:`holds` is its Python twin (pinned equal by test)."""

    kinds: tuple[str, ...]
    languages: tuple[str, ...]
    cells: tuple[str, ...]

    def params(self) -> dict[str, list[str]]:
        return {
            "hold_kinds": list(self.kinds),
            "hold_langs": list(self.languages),
            "hold_cells": list(self.cells),
        }

    def holds(self, source_type, language: str) -> bool:
        st = str(source_type)
        return st in self.kinds and (
            str(language) in self.languages or f"{st}/{language}" in self.cells
        )


#: The ONE fragment the three candidate statements of ``km.claims.contradict`` append (alias ``c`` = ``km.claims``).
#: Binds: :meth:`ContradictionHold.params`. The CASTs keep an EMPTY list typed (an empty hold excludes nothing).
CONTRADICTION_HOLD_SQL = (
    " AND NOT (c.source_type::text = ANY(CAST(:hold_kinds AS text[]))"
    " AND (c.language = ANY(CAST(:hold_langs AS text[]))"
    " OR (c.source_type::text || '/' || c.language) = ANY(CAST(:hold_cells AS text[]))))"
)


def _t1_governed(rows: Iterable[GateRowView], *, t1_retire: bool) -> bool:
    """Arm 1's row test: do the cell's GOVERNING rows include an r3-stamped ``T1-transferred`` ``f1`` row?
    (A T1 row superseded by a lit, adequately pooled silver row does not govern: the cell is then lit by another
    instrument and R-143-75 does not reach it.)"""
    governing, _ = governing_rows(rows, t1_retire=t1_retire)
    return any(r.trust == Trust.T1 and r.metric == "f1" and r.r3_stamped for r in governing)


def contradiction_hold(
    conn: Connection, *, cfg: dict | None = None, t1_retire: bool | None = None
) -> ContradictionHold:
    """The hold in force — computed ONCE per contradict job (one scan of ``km.strata_gates``, read from the corpus
    database on the personal plane). FAIL CLOSED: a bad lever value or an unreadable table RAISES (the job fails;
    nothing is minted); an empty release list holds every ruling-trusted language."""
    from km.common.db import allowlist_read

    if cfg is None:
        cfg = _loaded_toml()
    trusted, released = validate_ruling_levers(cfg)
    held_languages = set(trusted - released)
    # R-147-198: a `mixed` fact canonical by ruling left advisory with its modality unmeasured like its languages'
    # (INV.05f); it is released only when every language it can roll up is released.
    if mixed_follows(trusted, cfg) and not mixed_follows(released, cfg):
        held_languages.add(MIXED_LABEL)
    if t1_retire is None:
        t1_retire = t1_retire_enabled(cfg)
    with allowlist_read(conn) as gates:
        cells = _census_cells(gates)
    # No machine row is read for a language trusted by ruling, so none holds it either: arm 2 alone decides, and the
    # owner's release reaches it.
    ruled = ruling_trusted_labels(cfg)
    t1_lit = {
        lg
        for (_st, lg), rows in cells.items()
        if lg not in ruled and _t1_governed(rows, t1_retire=t1_retire)
    }
    held = sorted(f"{st}/{lg}" for lg in t1_lit for st in CLAIM_ELIGIBLE_SOURCE_TYPES)
    return ContradictionHold(
        kinds=tuple(sorted(CLAIM_ELIGIBLE_SOURCE_TYPES)),
        languages=tuple(sorted(held_languages)),
        cells=tuple(held),
    )


#: Live extraction rows of the named languages, by trust — the m4 guard's read (a row written BEFORE a language
#: joined the list stays recorded and is not read for it).
_RULING_ROWS_SQL = text(
    "SELECT source_type::text AS source_type, language, trust::text AS trust, count(*) AS n"
    "  FROM km.strata_gates"
    " WHERE stage = 'extraction' AND language = ANY(CAST(:langs AS text[]))"
    " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
)


def ruling_census(conn: Connection, *, cfg: dict | None = None) -> dict[str, Any]:
    """``km status`` / ``km strata show``'s carrier for the two ruling levers and the hold (a posture lever with no
    carrier is a silent degradation). Keys: ``trusted`` / ``released`` / ``held_languages`` (sorted lists),
    ``held_cells`` (arm 1), ``kinds`` (the hold's reach), ``live_rows`` — extraction rows that exist for a
    ruling-trusted language, ``live_rows_below_gold`` — those the D1 (b) refusal would not have written (written
    before the language joined the list; recorded, not read), and
    ``live_rows_by_cell`` (the lever's languages and, when ``mixed_by_ruling``, the ``mixed`` rollup:
    :func:`ruling_trusted_labels`)."""
    hold = contradiction_hold(conn, cfg=cfg)
    trusted, released = validate_ruling_levers(cfg)
    labels = ruling_trusted_labels(cfg)
    by_cell: dict[str, dict[str, int]] = {}
    total = below = 0
    if labels:
        for r in conn.execute(_RULING_ROWS_SQL, {"langs": sorted(labels)}).mappings():
            by_cell.setdefault(f"{r['source_type']}/{r['language']}", {})[r["trust"]] = int(r["n"])
            total += int(r["n"])
            if r["trust"] != Trust.HUMAN_GOLD.value:
                below += int(r["n"])
    return {
        "trusted": sorted(trusted),
        "mixed_by_ruling": MIXED_LABEL in labels,
        "released": sorted(released),
        "held_languages": list(hold.languages),
        "held_cells": list(hold.cells),
        "kinds": list(hold.kinds),
        "live_rows": total,
        "live_rows_below_gold": below,
        "live_rows_by_cell": dict(sorted(by_cell.items())),
    }
