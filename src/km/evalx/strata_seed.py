"""Walk strata-gate seed (OI-66) — a labelled, revertible ``passing=true`` seed.

A first-class language that is not trusted by ruling and has NO gate row would otherwise be born
tension-dark: :func:`km.claims.strata.stratum_failing` degrades it to advisory (invariant 5,
fail-safe), and ``km.claims.contradict`` excludes advisory claims. This seed writes 16
``passing=true`` extraction rows. The verdict is by LANGUAGE (R-147-198): the rows light ``en`` and
``ru`` in every document type; the ``und`` / ``mixed`` rows are recorded and light nothing (only
``human-gold`` is read for text that names no single language).

Two honestly-separated tiers, distinguished by metric name AND eval_run_id so real gold
never collides with or silently overwrites the seed, and so the seed is visibly NOT a
measurement:

* **Tier 1 — ``citation_fail_rate_parity`` (3 rows)**: (standard,en) 0.0941, (standard,ru)
  0.0702, (paper,ru) 0.0558; threshold 0.1412 = the pooled html/other crawl mean (0.0912)
  + ``citation_rollup_alert_margin`` (0.05). This is NOT a gold F1 gate — there is no
  gold. It records "grounding fidelity in this stratum is no worse than the html/other
  cohort the CLAIM_ELIGIBLE carve-out already trusts unconditionally". The seed languages
  are attributed from the crawl documents' chunk/document language, NOT the manifest
  (the paper doc's manifest language is null).

* **Tier 2 — ``walk_provisional_trust`` (13 rows)**: the remaining {standard,techdoc,
  textbook,paper} × {en,ru,mixed,und} cells; ``measured``/``threshold`` NULL. ZERO
  evidence — a deliberate, recorded, time-boxed suspension of invariant 5 for the walk
  only, on the grounds that the crawl's six measured strata show no type-driven separation
  and the alternative is a walk whose highest-authority quarter is unmeasurable. The NULL
  ``measured`` column makes the absence of evidence visible in the table itself; a single
  ``revert=True`` call removes them. Do NOT cite these rows as "the strata passed".

``contract``/``email``/``chat`` are deliberately NOT seeded — the corpus contains none,
and leaving them fail-closed keeps invariant 5 live for anything unexpected.

Only ``passing=true`` rows are worth writing: a cell's verdict is ``any(degrading)`` over its
governing rows (:func:`km.claims.strata.cell_degrading`) and the language is lit only while ALL its
measured types pass, so a seeded passing row can
never mask a later FAILING gold row (the fail-safe direction is preserved — see
``test_later_failing_gold_f1_row_still_degrades``), and a ``passing=false`` seed would be
behaviourally identical to no row but sticky. (Wording corrected at OI-339, session 81: the
scalar ``bool_or(NOT passing)`` this paragraph used to name became the cell's ROWS reduced in
Python. ⚠ A ``seed-unevidenced`` row is never superseded by the OI-339 retire rule — that rule
only ever retires ``T1-transferred`` rows — so the fail-safe reading above is unchanged in
BOTH lever states.)

Crossing contract (reuses T13-DA-5, the eval writer's semantics): the FIRST seed on an
empty ``strata_gates`` crosses ``en`` and ``ru`` True→False and enqueues one
``advisory_sweep`` job per seeded cell of the two and per further source type they have text in,
pinned basis ``{"f1": False,
"modality_accuracy": False, "marginal": False}`` ([F19]), ``failing=False`` — independent of whether any claims
exist. A re-run enqueues 0 (no crossing). ``revert=True`` deletes only the two seed
run_ids and enqueues the reverse-crossing sweeps (``failing=True``). Everything runs in
the caller's transaction (one-transaction-per-stage guarantee).

``FRAME_LANGUAGES`` is NOT the seed table: since OI-429 it is the seed's languages UNION the
frame-only ``ZH_FRAME_OPENING``, so `km health`'s lockstep check can name ``zh`` without any
zh row being written here. See that constant. Session 142 (lane fa-frame) adds the second
frame-only union, ``FA_FRAME_OPENING``, on the same terms.

Layering: this module lives under ``km/evalx`` (CLI-side tooling, not the resolve hot
path). Since A4 it writes through ``km.claims.spot_check.upsert_gate_row`` — the ONE per-row
gate write, carrying the instrument label and the monotone-trust refusal — rather than through
its own copy of the SQL; the import direction (evalx→claims) is the permitted one, so the
documented claims↛evalx decoupling is preserved.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

log = logging.getLogger(__name__)

PARITY_RUN_ID = "seed:walk-parity-2026-07-21"
POSTURE_RUN_ID = "seed:walk-posture-2026-07-21"

#: The single CLI-facing profile identifier for this seed.
WALK_PROFILE = "walk-2026-07-21"

_PARITY_THRESHOLD = 0.1412  # html/other pooled crawl mean 0.0912 + margin 0.05
_PINNED_BASIS = {"f1": False, "modality_accuracy": False, "marginal": False}

#: The metric names this writer can put in ``km.strata_gates``. Declared rather than left
#: implicit in ``_build_profile`` so ``km.claims.strata_margin.writer_metrics`` can enumerate
#: every writer's metrics and prove the margin-guard allow-list is closed (OI-182 / A3).
SEED_METRICS: tuple[str, ...] = ("citation_fail_rate_parity", "walk_provisional_trust")

#: The 16 seed rows, verbatim (do NOT recompute at runtime — the crawl is finished and the
#: numbers must be auditable). 3 measured parity rows + 13 NULL-measured posture rows.
_TIER1 = (
    ("standard", "en", 0.0941),
    ("standard", "ru", 0.0702),
    ("paper", "ru", 0.0558),
)
_TIER2_CELLS = (
    ("standard", "mixed"),
    ("standard", "und"),
    ("techdoc", "en"),
    ("techdoc", "ru"),
    ("techdoc", "mixed"),
    ("techdoc", "und"),
    ("textbook", "en"),
    ("textbook", "ru"),
    ("textbook", "mixed"),
    ("textbook", "und"),
    ("paper", "en"),
    ("paper", "mixed"),
    ("paper", "und"),
)

#: **OI-429 / W8-4 step 5, owner ruling D4.3 (session 101) — the FRAME-ONLY zh opening.**
#: `zh` is ACTIVE and W8-3 lane Z (E9 B3) opened the three `km.evalx.goldset` `language`
#: Literals to it, but this module's 16 seed cells stop at {en, ru, mixed, und}, so the
#: DERIVED frame below could not name zh — and `km health`'s `lang.registry_lockstep`
#: clause (v) fails "a first-class language MISSING from a frame" the moment W8-5's §G leg
#: sets `[languages].first_class += zh`.
#:
#: Widening the frame by SEEDING zh cells would be the wrong instrument: `seed_walk_strata`
#: writes `passing = True` `seed-unevidenced` gate rows, and zh gate rows are the zh
#: rehearsal's `--write-gates` act and W8-5's §G leg — not this one. So the frame is widened
#: by an EXPLICIT UNION and `_TIER1`/`_TIER2_CELLS` are untouched: `km strata seed` still
#: writes exactly 16 rows and no zh row.
#:
#: ⚠ FRAME-ONLY until W8-5's §G leg writes zh's gate rows. Membership here says "the eval
#: frame can NAME zh"; it never says zh has a `km.strata_gates` row, and it never says zh is
#: `first_class` (the flip is W8-5's — landed at G.6c, `[languages].first_class += zh` — and
#: `km.claims.strata.stratum_failing` still degrades
#: zh to advisory while it has no row — UNLESS km.toml `[strata].trusted_by_ruling` names
#: zh: owner rulings R-143-77 / R-143-80 make it canonical with no row; this module is unchanged by that).
ZH_FRAME_OPENING: frozenset[str] = frozenset({"zh"})

#: **Session 142, lane fa-frame (plan lane C6a; Farsi inventory FA-FC-B item B2) — the
#: FRAME-ONLY fa opening.** The same instrument as the zh one above, for the same reason: `fa`
#: is ACTIVE (migration 0065, `km.toml [languages].active`) and the three `km.evalx.goldset`
#: `language` Literals now admit it, so the DERIVED frame must name it too — otherwise
#: `lang.registry_lockstep` clause (v) fails "a first-class language MISSING from a frame" on
#: the day `[languages].first_class` gains fa.
#:
#: ⚠ FRAME-ONLY, and it stays that way in this module. Membership here says "the eval frame
#: can NAME fa". It does NOT say fa is `first_class` (that flip is one version-and-checksum
#: commit, lane H-VERSION's), it writes no `km.strata_gates` row (`km strata seed` still
#: writes exactly 16 rows and no fa row — fa gate rows are a `--write-gates` reading), and
#: `km.claims.strata.stratum_failing` still degrades fa to advisory while it has
#: no row — UNLESS km.toml `[strata].trusted_by_ruling` names fa (owner ruling R-143-76: canonical
#: with no row, by a no-row default of the predicate; still no seed row and no gate row here).
#:
#: ⚠ The opening is legal only while fa is ACTIVE: clause (v) reports an ACTIVE,
#: not-yet-first-class frame member (`measured.enum_active_not_first_class`) and FAILS a
#: member that is neither. Deactivating fa in km.toml without narrowing this frame is drift
#: the check names (tests/unit/health/test_checks_lang.py, `TestFaFrameOnlyOpening`).
FA_FRAME_OPENING: frozenset[str] = frozenset({"fa"})

#: Every language the walk strata frame enumerates (E8 §A8): the seed's own cells, read
#: rather than restated, so `km health`'s lang.registry_lockstep cannot drift from the seed,
#: UNION the two frame-only openings above (OI-429 for zh; session 142 lane fa-frame for fa)
#: — the members that are deliberately not seed cells. `mixed`/`und` are frame-only labels
#: (a rollup and an abstention), never registry codes.
FRAME_LANGUAGES: frozenset[str] = (
    frozenset([lang for _st, lang, _measured in _TIER1] + [lang for _st, lang in _TIER2_CELLS])
    | ZH_FRAME_OPENING
    | FA_FRAME_OPENING
)


def _build_profile() -> tuple[dict, ...]:
    rows: list[dict] = []
    for st, lang, measured in _TIER1:
        rows.append(
            {
                "source_type": st,
                "language": lang,
                "stage": "extraction",
                "metric": "citation_fail_rate_parity",
                "measured": measured,
                "threshold": _PARITY_THRESHOLD,
                "passing": True,
                "eval_run_id": PARITY_RUN_ID,
            }
        )
    for st, lang in _TIER2_CELLS:
        rows.append(
            {
                "source_type": st,
                "language": lang,
                "stage": "extraction",
                "metric": "walk_provisional_trust",
                "measured": None,
                "threshold": None,
                "passing": True,
                "eval_run_id": POSTURE_RUN_ID,
            }
        )
    return tuple(rows)


#: Frozen 16-row seed table. Each row is a distinct ``(source_type, language)`` cell.
WALK_SEED_PROFILE: tuple[dict, ...] = _build_profile()


def seed_walk_strata(conn: Connection, *, revert: bool = False) -> list[dict]:
    """Seed (or, with ``revert=True``, remove) the 16 walk strata-gate rows.

    Computes each language's effective degradation state before and after the write, enqueues
    one ``advisory_sweep`` per source type of a crossed language (pinned basis, ``failing`` = the post-state),
    and writes one audit row — all in the caller's transaction. Returns the list of
    crossing dicts. Idempotent: a re-run produces no crossing and no new sweeps.
    """
    # Imported here (not at module top) to keep import order clean; evalx→claims and
    # evalx→orchestrator are both permitted directions.
    from km.claims.spot_check import sweep_cells, upsert_gate_row
    from km.claims.strata import stratum_failing
    from km.claims.strata_trust import Trust
    from km.orchestrator.core import enqueue

    cells = [(r["source_type"], r["language"]) for r in WALK_SEED_PROFILE]
    before = {code: stratum_failing(conn, code) for code in {c[1] for c in cells}}

    if revert:
        conn.execute(
            text("DELETE FROM km.strata_gates WHERE eval_run_id = ANY(:ids)"),
            {"ids": [PARITY_RUN_ID, POSTURE_RUN_ID]},
        )
    else:
        for row in WALK_SEED_PROFILE:
            # A4-9 / [F4b]: the seed writes through the ONE per-row upsert, so it carries the
            # instrument label (`seed-unevidenced` — thirteen of these sixteen rows have zero
            # evidence, which is the whole point of the label) and the monotone-trust refusal,
            # while keeping its OWN two eval_run_ids (`km strata revert` deletes by exactly
            # those two), its own crossing logic and its own pinned sweep payload. Routing the
            # whole seed through `write_gate_rows` would stamp one run id on all sixteen rows
            # and break the revert.
            upsert_gate_row(conn, row, trust=Trust.SEED)

    after = {code: stratum_failing(conn, code) for code in before}
    run_ids = {(r["source_type"], r["language"]): r["eval_run_id"] for r in WALK_SEED_PROFILE}

    crossings: list[dict] = []
    # The verdict is the language's (R-147-198): a crossing sweeps every type it has text in.
    crossed = {code for code in before if before[code] != after[code]}
    for cell in sweep_cells(conn, crossed, cells):
        failing = after[cell[1]]
        crossings.append({"source_type": cell[0], "language": cell[1], "failing": failing})
        enqueue(
            conn,
            "advisory_sweep",
            doc_id=None,
            payload={
                "source_type": cell[0],
                "language": cell[1],
                "failing": failing,
                "basis": dict(_PINNED_BASIS),
                "eval_run_id": run_ids.get(cell, POSTURE_RUN_ID),
            },
        )

    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES ('system', 'strata_gates.seed_walk', CAST(:ref AS jsonb))"
        ),
        {
            "ref": json.dumps(
                {
                    "profile": WALK_PROFILE,
                    "rows": 0 if revert else len(WALK_SEED_PROFILE),
                    "crossings": len(crossings),
                    "revert": revert,
                }
            )
        },
    )
    log.info(
        "strata_gates.seed_walk profile=%s revert=%s rows=%d crossings=%d",
        WALK_PROFILE,
        revert,
        0 if revert else len(WALK_SEED_PROFILE),
        len(crossings),
    )
    return crossings
