"""E8 §A6.3 — is a silver spot check DUE for a language, and is a recorded one STALE?

ONE fact, TWO consumers, so it has ONE home: `km health`'s `lang.spot_check_due` renders it
for the operator, and the chunk stage writes a throttled `claims.spot_check_due` degradation
event when a language CROSSES the threshold. The event is what makes the crossing visible at
once and with no timer at all (D-IMPL-200, and the owner's no-recurring-QA rule): `km status`
renders only the newest PERSISTED snapshot, so a health check shows nothing before the next run
of `km health`, by hand or by `km-health.timer` where that is enabled.

Neither surface degrades anything and neither runs a model. If the Fable lane is unavailable
the language STAYS supported with the signal visible — the ruled posture (2026-09-02).

The WRITE half lives in the same module, so the rule that says a spot check is due and the rule
that clears it are read from the same file: :func:`write_gate_rows` (factored out of
``km.evalx.report._write_and_sweep`` so the eval reporter and the spot check share ONE crossing
rule) and :func:`write_spot_check_rows` (the refusals the instrument's authority rests on, plus
the language-wide sweep).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from km.claims import strata_margin
from km.claims.prompt import live_extractor_version
from km.claims.strata_trust import Trust, at_least
from km.claims.strata_trust import coerce as coerce_trust
from km.common import lang

__all__ = [
    "DUE_COUNTS_SQL",
    "NEWEST_ROW_SQL",
    "PRIOR_PASSING_SQL",
    "PRIOR_TRUST_SQL",
    "SPOT_CHECK_METRICS",
    "TIER_MODEL_REVISION",
    "UPSERT_SQL",
    "DueReading",
    "due_languages",
    "run_id_carries_version",
    "spot_check_run_id",
    "sweep_cells",
    "upsert_gate_row",
    "write_gate_rows",
    "write_spot_check_rows",
]

# ---------------------------------------------------------------------------
# the DUE reading
# ---------------------------------------------------------------------------

#: Chunks per language over the documents that can produce claims. One grouped aggregate over
#: `km.chunks` (6,907 rows live, measured 2026-09-02) joined through `documents_active_idx`
#: (a partial index on exactly this status pair) — bounded, no vector column, no ORDER BY on
#: one (OI-201). `degraded` is included deliberately: a degraded document still produces
#: claims through force_accept, so its chunks bear on the trust question. Anything upstream
#: of `active` (intake/processing) has no chunks yet; `quarantined`/`rejected`/`superseded`
#: produce no claims.
#: OI-497 (lane FC, session 111, controller call D2): ``kind <> 'visual'`` — a figure chunk carries its
#: caption's detected language (FC-1) but mints no claim (``extract.ELIGIBLE_KINDS``), so it is no
#: claim population; without the guard a figure-only cell passes a refusal meant for "a row about
#: nothing" (fail-open). Pinned by ``tests/integration/test_figure_chunk_population_guards.py``.
#: OI-627 (session 127): an OI-625 HARD-SPLIT piece (an over-cap span of an OCR-failure page cut by length) is
#: stored ``extract_eligible = false`` one-way, so it mints no claim either -- same rule, excluded. ``hard_split`` is not a
#: column: its carrier is ``documents.meta.chunk_hard_split.seqs`` (written in the chunk stage transaction, REPLACE), read
#: on the document row the query already joins. Pinned by ``tests/integration/test_hard_split_chunk_tallies.py``.
DUE_COUNTS_SQL = text(
    "SELECT c.language, count(*) AS n"
    "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
    " WHERE d.status IN ('active', 'degraded') AND NOT c.graphic_dropped"
    "   AND c.kind <> 'visual'"
    "   AND NOT COALESCE(d.meta->'chunk_hard_split'->'seqs' @> to_jsonb(c.seq), false)"
    " GROUP BY 1"
)

#: The NEWEST recorded spot-check row per language, with the `eval_run_id` that says which
#: extractor it measured (ruling R-3). ~30-row table; DISTINCT ON is a sort of tens of rows.
NEWEST_ROW_SQL = text(
    r"SELECT DISTINCT ON (language) language, coalesce(eval_run_id, '') AS eval_run_id"
    r"  FROM km.strata_gates"
    r" WHERE stage = 'extraction' AND metric LIKE 'spot\_check%'"
    r" ORDER BY language, updated_at DESC"
)


@dataclass(frozen=True)
class DueReading:
    """What the corpus says about spot-check coverage right now. Data only."""

    threshold: int
    chunk_counts: dict[str, int]
    #: language -> chunk count: SUPPORTED, past the threshold, no `spot_check%` row at all.
    due: dict[str, int]
    #: language -> {"chunks": int, "eval_run_id": str}: a row exists but measures a RETIRED
    #: extractor, so it is not evidence about the deployed one.
    stale: dict[str, dict[str, Any]]

    @property
    def names(self) -> list[str]:
        """Every language needing attention, due or stale — what the operator reads."""
        return sorted({*self.due, *self.stale})


def due_languages(conn: Any, cfg: dict | None = None) -> DueReading:
    """Languages whose canonical-by-default trust has no LIVE instrument behind it.

    DUE: the language's PURE tier is ``SUPPORTED`` (ready script, not first-class), the
    corpus holds strictly MORE than ``[languages].spot_check_chunk_threshold`` chunks in it,
    and no ``spot_check%`` row exists.

    STALE: a row exists, but its ``eval_run_id`` does not carry the live
    ``EXTRACTOR_VERSION``. A spot check measures ONE extractor; a prompt flip or model swap
    retires it. Enforcing that by string comparison — rather than by a sentence in a runbook
    — is what makes "re-check is change-triggered" a mechanism (D-IMPL-191).

    Not reported: first-class languages (gold measures them), ``und``/``mixed`` (frame-only
    labels — an abstention and a rollup), unsupported-script languages (already advisory
    everywhere; only the script machinery can lift them, never a spot check), and a language
    already demoted by a recorded FAILING row (asking for the check again is noise — the
    pure tier is still SUPPORTED, but the row is present and current).
    """
    threshold = lang.spot_check_chunk_threshold(cfg)
    counts = {row.language: int(row.n) for row in conn.execute(DUE_COUNTS_SQL)}
    newest = {row.language: row.eval_run_id for row in conn.execute(NEWEST_ROW_SQL)}
    first = lang.first_class(cfg)
    due: dict[str, int] = {}
    stale: dict[str, dict[str, Any]] = {}
    for code, n in sorted(counts.items()):
        if code in first or code in ("und", "mixed"):
            continue
        if n <= threshold:  # "more than" — spec §A6.3, the toml comment and this agree
            continue
        if lang.tier_of(code, cfg=cfg) is not lang.Tier.SUPPORTED:
            continue
        run_id = newest.get(code)
        if run_id is None:
            due[code] = n
        elif not run_id_carries_version(run_id, live_extractor_version(cfg)):
            stale[code] = {"chunks": n, "eval_run_id": run_id}
    return DueReading(threshold=threshold, chunk_counts=counts, due=due, stale=stale)


# ---------------------------------------------------------------------------
# the WRITE half
# ---------------------------------------------------------------------------

#: The two metric names Task 6's predicate matches with `metric LIKE 'spot\_check%'`.
SPOT_CHECK_METRICS: tuple[str, ...] = ("spot_check_recall_floor", "spot_check_precision")

#: Revision of the TIER MODEL itself, stamped into every eval_run_id beside the extractor
#: version so a change to `tier_of`'s rules can be told apart from a change to the prompt.
TIER_MODEL_REVISION = "tiers-r3"

UPSERT_SQL = text(
    """
    INSERT INTO km.strata_gates
        (source_type, language, stage, metric, measured, threshold, passing,
         eval_run_id, trust, evidence, updated_at)
    VALUES
        (:source_type, :language, :stage, :metric, :measured, :threshold, :passing,
         :eval_run_id, :trust, CAST(:evidence AS jsonb), now())
    ON CONFLICT (source_type, language, stage, metric) DO UPDATE SET
        measured    = EXCLUDED.measured,
        threshold   = EXCLUDED.threshold,
        passing     = EXCLUDED.passing,
        eval_run_id = EXCLUDED.eval_run_id,
        trust       = EXCLUDED.trust,
        evidence    = EXCLUDED.evidence,
        updated_at  = now()
    """
)

PRIOR_PASSING_SQL = text(
    "SELECT passing FROM km.strata_gates "
    "WHERE source_type = :source_type AND language = :language "
    "  AND stage = :stage AND metric = :metric"
)

#: The prior row's INSTRUMENT, read beside :data:`PRIOR_PASSING_SQL` so the monotone-trust
#: refusal costs no extra round trip on a row that is being written anyway.
PRIOR_TRUST_SQL = text(
    "SELECT trust FROM km.strata_gates "
    "WHERE source_type = :source_type AND language = :language "
    "  AND stage = :stage AND metric = :metric"
)


def upsert_gate_row(
    conn: Any,
    row: dict,
    *,
    trust: Trust,
    eval_run_id: str | None = None,
    evidence: dict | None = None,
) -> None:
    """Write ONE ``km.strata_gates`` row, stating its INSTRUMENT, with the monotone refusal.

    **The one act every gate writer performs** (A4-9 / ``[F4b]``). Extracted to this level
    rather than routing every caller through :func:`write_gate_rows`, because the walk seed
    (:func:`km.evalx.strata_seed.seed_walk_strata`) legitimately differs above this line: it
    stamps TWO distinct ``eval_run_id``s across its sixteen rows (``km strata revert`` deletes
    by exactly those two ids) and it pins its own sweep payload. What it must NOT differ on is
    the row itself — the instrument label and the refusal — and that is what lives here.

    **Monotone trust (A4-5):** an upsert may not LOWER a cell's recorded trust. Without it a
    Fable-silver run, or a re-seed, could overwrite a ``human-gold`` row under the same primary
    key and the table would silently forget that a stronger instrument had spoken. This is the
    promotion-side twin of the demotion instrument's first-class refusal.

    ``eval_run_id`` may come from the argument (``write_gate_rows`` stamps one id on the whole
    batch) or from the row itself (the seed's two ids); the argument wins when given.
    ``evidence`` defaults to ``{}`` — the eval reporter's rows carry no denominators at all,
    and a row that records none must say so rather than inherit another row's.

    **A language trusted by owner ruling gets no machine row** (R-143-76 / R-143-77; review D1 (b), m3): an
    ``extraction`` row for a language in ``[strata].trusted_by_ruling`` — or for the ``mixed`` rollup once every
    first-class language is named there (R-147-198, :func:`km.claims.strata.ruling_trusted_labels`) — is REFUSED
    unless its instrument is ``human-gold``. "Its figures are reported and change nothing" is thereby a mechanism: a recorded row governs
    its cell (rows first), so no machine figure may become one. Scoped to ``stage = 'extraction'`` — resolution /
    contradiction rows carry language ``'*'`` and are untouched. Callers that write mixed-language batches skip
    such a cell BY NAME before they get here (``km.evalx.t1_governing`` writes none by construction; the silver
    harness's ``ruling-trusted`` skip).
    """
    trust = coerce_trust(trust)
    if str(row.get("stage")) == "extraction" and trust is not Trust.HUMAN_GOLD:
        from km.claims.strata import TRUSTED_BY_RULING_KEY, ruling_trusted_labels

        if str(row.get("language")) in ruling_trusted_labels():
            raise ValueError(
                f"refusing a {trust.value!r} extraction row for "
                f"{row['source_type']}/{row['language']}/{row['metric']}: {row['language']!r} is trusted BY "
                f"OWNER RULING (km.toml {TRUSTED_BY_RULING_KEY}; R-143-76 / R-143-77 / R-147-198) — its figures are "
                "report-only and only a human-gold row may govern its cells. Report the number; do not write it"
            )
    prior = conn.execute(PRIOR_TRUST_SQL, row).scalar()
    if prior is not None and not at_least(trust, prior):
        raise ValueError(
            f"refusing to lower the recorded trust of "
            f"{row['source_type']}/{row['language']}/{row['stage']}/{row['metric']} from "
            f"{prior!r} to {trust.value!r}: a gate row records WHAT INSTRUMENT measured the "
            "cell, and a weaker instrument overwriting a stronger one under the same primary "
            "key would make the table forget that the stronger one had spoken (D-IMPL-240 A4)"
        )
    payload = dict(row)
    if eval_run_id is not None:
        payload["eval_run_id"] = eval_run_id
    payload.setdefault("eval_run_id", None)
    payload["trust"] = trust.value
    payload["evidence"] = json.dumps(
        evidence if evidence is not None else row.get("evidence") or {}
    )
    conn.execute(UPSERT_SQL, payload)


#: Every source type in which the language has CHUNKS — the cells a language-wide demotion has
#: to sweep, and the populations a spot-check row is allowed to speak about.
#:
#: CHUNK language, not `documents.language` (review M3): `resolve` stratifies each claim on its
#: chunk's label (`c["language"]`), so a German paragraph inside an English standard puts claims
#: in `(standard, de)` while NO document carries `language = 'de'`. Measured on the post-E8
#: labelling rule over the live corpus, 23 `(source_type, language)` cells hold supported-language
#: chunks with no document of that language — `(standard, es|fr|uk|…)`, `(techdoc, de|it)`,
#: `(textbook, de|fr|pt|ro)`, ten html cells — every one of them unreachable by a failing spot
#: check while the query read `documents.language`. That is the retroactive half of ruling R-7
#: silently doing nothing.
#:
#: COST, stated (OI-201): one pass over `km.chunks` (6,907 rows live) joined to `km.documents` by
#: primary key. There is no index on `chunks.language`, so this is a sequential scan of chunks —
#: acceptable because it runs ONCE per spot-check write (never on the resolve hot path) and
#: touches no vector column. Deliberately NOT filtered on `documents.status`: a demotion that
#: reaches fewer cells than the claims it is about would be a fail-open.
#: OI-497 (lane FC, session 111, controller call D2): ``kind <> 'visual'`` — a figure chunk carries its
#: caption's detected language (FC-1) but mints no claim (``extract.ELIGIBLE_KINDS``), so it is no
#: claim population; without the guard a figure-only cell passes a refusal meant for "a row about
#: nothing" (fail-open). Pinned by ``tests/integration/test_figure_chunk_population_guards.py``.
#: OI-627 (session 127): an OI-625 HARD-SPLIT piece (an over-cap span of an OCR-failure page cut by length) is
#: stored ``extract_eligible = false`` one-way, so it mints no claim either -- same rule, excluded. ``hard_split`` is not a
#: column: its carrier is ``documents.meta.chunk_hard_split.seqs`` (written in the chunk stage transaction, REPLACE), read
#: on the document row the query already joins. Pinned by ``tests/integration/test_hard_split_chunk_tallies.py``.
_LANG_CELLS_SQL = text(
    "SELECT DISTINCT d.source_type::text AS source_type"
    "  FROM km.chunks ch JOIN km.documents d USING (doc_id)"
    " WHERE ch.language = :lang AND NOT ch.graphic_dropped AND ch.kind <> 'visual'"
    "   AND NOT COALESCE(d.meta->'chunk_hard_split'->'seqs' @> to_jsonb(ch.seq), false)"
)


def spot_check_run_id(language: str, day: str, *, extractor_version: str | None = None) -> str:
    """`silver:<lang>:<YYYY-MM-DD>:<extractor version>:<tier model revision>` (ruling R-3). The version
    defaults to the LIVE one, resolved at call time (D-383: :func:`km.claims.prompt.live_extractor_version`)."""
    version = extractor_version if extractor_version is not None else live_extractor_version()
    return f"silver:{language}:{day}:{version}:{TIER_MODEL_REVISION}"


def run_id_carries_version(run_id: str | None, version: str | None = None) -> bool:
    """Does ``run_id`` carry ``version`` as a COLON-DELIMITED FIELD? (review m1)

    Substring containment (`version in run_id`) makes a version like ``v1.3`` match a row stamped
    ``v1.30``, so a ROLLBACK to v1.3 would read the newer row as current evidence
    about the deployed prompt — the "stale row reads as current" hole ruling R-3 closes. The
    id's shape is :func:`spot_check_run_id`'s, so the version is one whole field of it.

    The SQL half of the same rule lives in ``km.claims.strata._CENSUS_SQL``
    (``LIKE '%:' || :extractor_version || ':%'``); the two are pinned together by test.
    """
    if version is None:
        version = live_extractor_version()  # D-383: the live version, at call time
    return version in str(run_id or "").split(":")


def sweep_cells(
    conn: Any, languages: Iterable[str], cells: Iterable[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Every ``(source_type, language)`` pair a crossing of ``languages`` has to sweep: the types the language has
    CHUNKS in (:data:`_LANG_CELLS_SQL`) and the ``cells`` the caller wrote. The verdict is the language's; the type is
    only how ``advisory_sweep`` cuts its work."""
    out = {cell for cell in cells if cell[1] in set(languages)}
    for code in languages:
        out |= {(r.source_type, code) for r in conn.execute(_LANG_CELLS_SQL, {"lang": code})}
    return sorted(out)


def write_gate_rows(
    conn: Any,
    rows: list[dict],
    *,
    eval_run_id: str,
    cells: list[tuple[str, str]],
    trust: Trust,
) -> list[dict]:
    """Upsert gate rows, return per-metric flips, and enqueue the ``advisory_sweep`` jobs of every
    LANGUAGE whose EFFECTIVE degradation state crossed — all in the caller's transaction (atomic:
    gate write + sweep enqueue can't tear).

    Factored out of ``km.evalx.report._write_and_sweep`` so the eval reporter and the spot
    check share ONE crossing rule. The verdict is the language's (R-147-198), so a crossing sweeps
    every source type the language has text in (:func:`sweep_cells`), not only the ``cells`` the
    caller names.

    The state is read BEFORE any write (M2/M20). A language that already reads degraded by default
    does not cross on a FAILING measurement (True->True): every claim inserted meanwhile was stamped
    'stratum_gate' at insert (resolve._commit, same predicate). Its first PASSING measurement is the
    real crossing (True->False) and sweeps the recovery. Deliberate limit: ``before`` is the
    predicate's CURRENT reading, not what stored claims actually got; claims stored under an older
    PREDICATE are ``km strata resweep``'s work, never a trigger change here.

    ``trust`` is a REQUIRED keyword (OI-192 / D-IMPL-240 A4): every caller states the
    instrument its rows came from. No default — a default is exactly how the reporter's
    synthetic-transfer rows would come to be labelled as something stronger. Per-row
    ``evidence`` (denominators, pack sha, rule id) rides on the row dict and defaults to
    ``{}``; :func:`upsert_gate_row` carries the monotone-trust refusal.
    """
    from km.claims.strata import stratum_failing
    from km.orchestrator.core import enqueue

    before = {code: stratum_failing(conn, code) for code in {language for _st, language in cells}}
    flips: list[dict] = []
    for row in rows:
        prior = conn.execute(PRIOR_PASSING_SQL, row).scalar()  # None when absent
        was_passing = True if prior is None else bool(prior)
        upsert_gate_row(conn, row, trust=trust, eval_run_id=eval_run_id)
        if was_passing != row["passing"]:
            flips.append(
                {
                    "source_type": row["source_type"],
                    "language": row["language"],
                    "stage": row["stage"],
                    "metric": row["metric"],
                    "was_passing": was_passing,
                    "now_passing": row["passing"],
                }
            )
    # Effective state AFTER the writes; every cell of a language that crossed is swept.
    # eval_run_id doubles as the M1 repeatable-enqueue nonce (Global constraint 7).
    after = {code: stratum_failing(conn, code) for code in before}
    crossed = {code for code in before if after[code] != before[code]}
    for cell in sweep_cells(conn, crossed, cells):
        # Pinned payload contract: basis is ALWAYS {"f1": bool, "modality_accuracy": bool}
        # (T13-DA-5), seeded False so a skipped gate still emits the full pinned shape.
        #
        # ⚠ EXTENDED by OI-182 ([F19], D-IMPL-240 A3): a third key `marginal`, always present,
        # always False unless one of the language's rows in THIS write passed inside the 0.01
        # margin. Without it a lit->marginal crossing would enqueue `failing: true` with an
        # all-False basis, and the sweep's audit ref would read "degraded for no basis" — the
        # crossing is real (the cell's claims go advisory) and the payload has to say why.
        # `marginal` is not a metric name, so it cannot collide with the metric keys below.
        # The rows are the LANGUAGE's: they moved it, whichever type each was measured in.
        lang_rows = [r for r in rows if r["stage"] == "extraction" and r["language"] == cell[1]]
        basis: dict[str, bool] = {"f1": False, "modality_accuracy": False, "marginal": False}
        for r in lang_rows:
            basis[r["metric"]] = basis.get(r["metric"], False) or not r["passing"]
        basis["marginal"] = any(
            strata_margin.is_marginal(
                stage=r["stage"],
                metric=r["metric"],
                measured=r.get("measured"),
                threshold=r.get("threshold"),
                passing=r["passing"],
            )
            for r in lang_rows
        )
        enqueue(
            conn,
            "advisory_sweep",
            doc_id=None,
            payload={
                "source_type": cell[0],
                "language": cell[1],
                "failing": after[cell[1]],
                "basis": basis,
                "eval_run_id": eval_run_id,
            },
        )
    return flips


def write_spot_check_rows(
    conn: Any,
    language: str,
    rows: list[dict],
    *,
    eval_run_id: str,
    cfg: dict | None = None,
) -> list[dict]:
    """Write one language's spot-check rows, with the refusals the instrument's authority
    rests on.

    REFUSALS, each because the alternative is a silent lie:

    * a language whose SCRIPT is not ``SCRIPT_READY`` — including ``und``/``mixed``/``foreign``,
      which no table places. The predicate would not read such a row anyway (only ``human-gold``
      rows are read for them). Only E9-style gold may light an unsupported script; a silver spot
      check may never (ruling R-9).
    * a FIRST-CLASS language — en/ru are measured by gold, and a silver row would overwrite the
      stronger instrument under the same primary key.
    * an ``eval_run_id`` that does not carry the live ``EXTRACTOR_VERSION`` — a row that cannot
      be recognised as current is a row Task 6's predicate will ignore, which is worse than no
      row at all because the report would claim coverage.

    * a cell holding ZERO chunks of the language (review M2): the row would describe a
      population the store does not contain. It is what a PILOT run produces — the German pilot
      drew `und`-labelled claims out of German documents and stamped them `de` with `--label`,
      while live km holds 0 `de` chunks — and the runbook sentence "the pilot must never be
      followed by write-gates" is prose where D-IMPL-191 requires a mechanism.

    The sweep is language-wide: ``cells`` is every source type in which the language has CHUNKS
    (see :data:`_LANG_CELLS_SQL` — chunk language is what claims are stratified on).
    """
    if language in lang.first_class(cfg):
        raise ValueError(
            f"{language!r} is first-class: gold measures it, and a Fable-silver row must not "
            "overwrite a gold row under the same (source_type, language, stage, metric) key"
        )
    script = lang.script_of_code(language)
    if script is None:
        raise ValueError(
            f"{language!r} is not a measurable language (no script placed for it — the "
            "frame-only labels und/mixed and the retired label foreign land here)"
        )
    if not lang.SCRIPT_READY[script]:
        raise ValueError(
            f"{language!r} uses {script.value}, whose script machinery is not ready: a silver "
            "spot check may never light an unsupported script (only E9-style gold can). See "
            "km.common.lang.SCRIPT_READINESS for what is open."
        )
    live = live_extractor_version(cfg)
    if not run_id_carries_version(eval_run_id, live):
        raise ValueError(
            f"eval_run_id {eval_run_id!r} does not carry the live extractor version "
            f"{live!r}; km.claims.strata would read the row as STALE and ignore it"
        )
    bad = sorted({r["metric"] for r in rows} - set(SPOT_CHECK_METRICS))
    if bad:
        raise ValueError(f"unknown spot-check metric(s) {bad}; expected {list(SPOT_CHECK_METRICS)}")
    populated = {r.source_type for r in conn.execute(_LANG_CELLS_SQL, {"lang": language}).all()}
    empty = sorted({row["source_type"] for row in rows} - populated)
    if empty:
        raise ValueError(
            f"cell(s) {empty} hold no `{language}` chunks: a gate row about a population the "
            "store does not contain is a row about nothing. This is the refusal a PILOT run "
            "hits — a sample drawn with --label de out of und-labelled claims is not a reading "
            "about German (review M2)."
        )
    cells = sorted((source_type, language) for source_type in populated)
    # The demotion instrument IS a Fable-silver real-corpus reading (D-IMPL-224: machine
    # reference, never human truth). Stating it makes the existing spot-check rows honest at
    # no cost, and it is the same label A4's promotion writer uses — one instrument, one word.
    return write_gate_rows(
        conn, rows, eval_run_id=eval_run_id, cells=cells, trust=Trust.SILVER_REAL
    )
