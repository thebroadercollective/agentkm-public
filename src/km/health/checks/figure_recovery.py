"""E7 / A8-L2 — `figures.recovery`: did the figure pipeline actually wire up?

ONE check, in its OWN module (declared deviation `[M1]` of the build plan): L1's
``figures.drop_census`` answers "what did we DROP", this answers "what did we RECOVER", and the
two have different producers, different queries and different owners.

**What it detects** (design §10 L2 item 8): a document whose ``documents.meta.figures`` is
non-empty and which has **zero `visual` chunks**. That combination cannot happen when the
pipeline is wired: normalize records a figure ONLY when the image file exists under this
document's ``derived/pages/<sha>/`` (the containment rule), and the chunker mints one `visual`
chunk per surviving ``[[FIGURE …]]`` token line. So the pair is a WIRING BREAK — and the usual
cause is the one CLAUDE.md names first: workers executing the code they LOADED after a deploy.
Hence the ``worker_restart`` undo hint.

**Construct validity (D-IMPL-246), because this one FAILs.**

* (a) *what moves it*: whether the chunk stage turned a recorded figure into a visual chunk.
  Binary, per document, written by the pipeline's own writers.
* (b) *what else moves it*: a document that has not reached `chunk` yet (excluded — the sample
  is restricted to `active`/`degraded` documents, which are past chunk by construction), and a
  document quarantined at a region that removed its visual chunks. **The second exclusion is
  executed, not merely described** (round-1 review M4): a `degraded` document, or one carrying an
  OPEN `km.doc_regions` quarantine, is listed in ``measured.excluded_not_wiring`` with its
  reason and is never counted as broken. Its zero-chunk state has a KNOWN cause that
  ``worker_restart`` cannot fix, and a FAIL whose undo hint cannot help is the S74 lesson.
* (c) *floor/ceiling*: floor 0 broken documents; ceiling = the number of sampled figure-bearing
  documents that are NOT excluded by (b). Both are computed by the query, not assumed; when the
  exclusions take all of them the verdict is UNKNOWN, never OK.
* (d) *known-better vs known-worse*: a correctly-drained document (figures > 0, visual > 0)
  against a document whose `meta.figures` was written while `km.chunks` holds no `visual` row —
  the shape a worker still running PRE-A8 code mints, which is exactly the cause
  ``worker_restart`` names. (The pre-A8 pptx deck is NOT the known-worse case: pre-A8 that route
  wrote no ``meta.figures`` either, so this check would read UNKNOWN on it, not FAIL.)

**Zero population is NOT a pass.** A sample in which no document carries a figure renders
UNKNOWN with the reason, never OK — the §5.2 rule-3 discipline, and the same call
``resolution.bind_guard_coverage`` makes about an empty ledger. The E-smoke pre-registration
reads this check OK *at drain end*, i.e. once figures exist.

Report-only alongside: how many of those documents carry a non-empty
``meta.figure_text_spans``. That number is moved by the MODEL (a refused delimiter split writes
no fence, §6.1) as much as by the pipeline, so it is an inspection number beside the verdict,
never part of it — read it with ``ingest.figure_text_unparsed`` on ``km status``.

**The CHART GUARD does not join this check's reading** (owner ruling, session 75). A figure the
guard withholds still mints its ``visual`` chunk and still carries its caption, so the FAIL
condition — a figure-bearing document with ZERO ``visual`` chunks, i.e. a wiring break — is
untouched by it; what it moves is the report-only span count, exactly as a §6.1 refusal does.
Its own rate is ``ingest.figure_text_scaffold_only`` on ``km status``, a separate line from
``ingest.figure_text_unparsed`` because it is a separate cause.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from km.health.context import HealthContext
from km.health.types import FAIL, OK, UNKNOWN, CheckResult

__all__ = ["CHECK_IDS", "PLANE", "check_figure_recovery"]

PLANE = "pipeline"

CHECK_IDS: tuple[str, ...] = ("figures.recovery",)

#: OI-722 (session 136) — the frame's hard cap. The frame is the FIGURE-BEARING population of
#: past-chunk documents, read in full up to this cap (ordered newest first, so a truncated frame
#: keeps the newest). ``km.documents`` is bounded by the corpus's document count (S26 caps it at
#: ~1,500), which is what makes a full read of it an OI-201-bounded shape — the same frame
#: ``figures.drop_census`` already reads (``documents.meta`` over every document). The cap sits
#: above that bound; hitting it is REPORTED (``frame_truncated``), never silent.
FRAME_CAP = 2_000

#: OI-722 / R-122-46 (CARD-3): the frame was the newest ``[health].doc_sample_n`` (25) documents,
#: which after a one-shot bulk submit is a block of figure-free documents (STORE-W: 0 of the
#: newest 50 carry figures while 203 of 890 active do,
#: eval/reports/session-136/pir/probes/p26_figrecovery_sample.out) — UNKNOWN on a healthy store,
#: and blind to a broken OLDER figure document. Now: every past-chunk (`active`/`degraded`)
#: document whose ``meta.figures`` is a non-empty array, newest first, capped, with the population
#: count taken BEFORE the cap (window over the filtered set). Each frame document descends into
#: ``km.chunks`` by ``chunks_doc_idx`` and ``km.doc_regions`` by ``doc_regions_doc_idx``; never an
#: aggregate over a vector column. Rejected / superseded documents are outside the frame by
#: construction (OI-720).
_RECOVERY_SQL = text(
    "WITH frame AS ("
    "  SELECT doc_id, sha256, filename, status::text AS status,"
    "         meta->'figures' AS figures,"
    "         COALESCE(meta->'figure_text_spans', '[]'::jsonb) AS spans,"
    "         count(*) OVER () AS population"
    "    FROM km.documents"
    "   WHERE status IN ('active', 'degraded')"
    "     AND jsonb_typeof(meta->'figures') = 'array'"
    "     AND jsonb_array_length(meta->'figures') > 0"
    "   ORDER BY ingested_at DESC, doc_id LIMIT :cap"
    ")"
    " SELECT doc_id, sha256, filename, status, population,"
    "        jsonb_array_length(figures) AS n_figures,"
    "        CASE WHEN jsonb_typeof(spans) = 'array' THEN jsonb_array_length(spans) ELSE 0 END"
    "          AS n_spans,"
    "        (SELECT count(*) FROM km.chunks c"
    "          WHERE c.doc_id = frame.doc_id AND c.kind = 'visual') AS n_visual,"
    # (b): an OPEN region quarantine is a KNOWN cause of a missing visual chunk. Indexed by
    # doc_regions_doc_idx, one row per frame document, bounded by the same cap.
    "        (SELECT count(*) FROM km.doc_regions r"
    "          WHERE r.doc_id = frame.doc_id AND r.status = 'quarantined')"
    "          AS n_quarantined_regions"
    "   FROM frame"
)

_EVIDENCE = (
    "km.health.checks.figure_recovery._RECOVERY_SQL — every active/degraded document whose"
    " meta.figures is non-empty (OI-722: the figure-bearing population, newest first, capped at"
    " FRAME_CAP), descending into km.chunks by chunks_doc_idx"
)


def check_figure_recovery(ctx: HealthContext) -> list[CheckResult]:
    ctx.bound()
    rows = ctx.conn.execute(_RECOVERY_SQL, {"cap": FRAME_CAP}).mappings().all()
    with_figures = len(rows)
    population = int(rows[0]["population"]) if rows else 0
    common: dict[str, Any] = {
        # OI-722: the documents READ (the frame), kept under its historical key — the W8-5
        # sheet's UNKNOWN-legit rule reads `documents_with_figures == 0`, which now means "no
        # past-chunk document carries a figure", the zero-population state it was written for.
        "sampled_documents": with_figures,
        "documents_with_figures": with_figures,
        "frame": "figure_bearing_population",
        "frame_cap": FRAME_CAP,
        "figure_bearing_population": population,
        "frame_truncated": population > with_figures,
    }
    if not with_figures:
        return [
            CheckResult(
                check_id="figures.recovery",
                plane=PLANE,
                status=UNKNOWN,
                measured=common,
                evidence=_EVIDENCE,
                detail=(
                    "no active/degraded document carries `meta.figures` — nothing to measure."
                    " This is the expected reading before the first figure-bearing document"
                    " drains; after a drain it means the figure ROUTES are not producing, which"
                    " is L1's `figures.drop_census`, not a wiring break here"
                ),
            )
        ]

    # (b), executed: a zero-chunk document with a KNOWN non-wiring cause is reported, never
    # counted. `worker_restart` is the wrong remedy for both, and a FAIL naming a lever that
    # cannot help is precisely what the S74 review class forbids.
    def _excluded_reason(row: Any) -> str | None:
        if int(row["n_quarantined_regions"]):
            return "region quarantine"
        if row["status"] == "degraded":
            return "document degraded"
        return None

    zero_chunk = [r for r in rows if not r["n_visual"]]
    excluded = [(r, x) for r in zero_chunk if (x := _excluded_reason(r)) is not None]
    broken = [r for r in zero_chunk if _excluded_reason(r) is None]
    judged = with_figures - len(excluded)
    frame_note = (
        f" (frame capped: the newest {with_figures} of {population} figure-bearing documents)"
        if population > with_figures
        else ""
    )
    measured = {
        **common,
        "figures_total": sum(int(r["n_figures"]) for r in rows),
        "visual_chunks_total": sum(int(r["n_visual"]) for r in rows),
        "documents_judged": judged,
        "documents_broken": len(broken),
        "documents_excluded_not_wiring": len(excluded),
        "excluded_not_wiring": [
            {
                "doc_id": str(r["doc_id"]),
                "filename": r["filename"],
                "status": r["status"],
                "reason": reason,
            }
            for r, reason in excluded[:10]
        ],
        # Report-only: moved by the MODEL (a §6.1 refusal writes no fence) as much as by the
        # pipeline, so it is never part of the verdict.
        "documents_with_figure_text_spans": sum(1 for r in rows if r["n_spans"]),
        "broken": [
            {
                "doc_id": str(r["doc_id"]),
                "sha256": r["sha256"],
                "filename": r["filename"],
                "status": r["status"],
                "figures": int(r["n_figures"]),
            }
            for r in broken[:10]
        ],
    }
    if not judged:
        # Every figure-bearing document in the sample has a known non-wiring cause: there is
        # nothing this check can decide. UNKNOWN, never OK (the §5.2 rule-3 discipline).
        return [
            CheckResult(
                check_id="figures.recovery",
                plane=PLANE,
                status=UNKNOWN,
                measured=measured,
                evidence=_EVIDENCE,
                detail=(
                    f"all {with_figures} figure-bearing documents are excluded as non-wiring"
                    " (degraded, or carrying an open region quarantine) — nothing to measure"
                ),
            )
        ]
    if broken:
        return [
            CheckResult(
                check_id="figures.recovery",
                plane=PLANE,
                status=FAIL,
                measured=measured,
                evidence=_EVIDENCE,
                undo_hint="worker_restart",
                detail=(
                    f"{len(broken)} of {judged} judged figure-bearing documents have ZERO visual"
                    " chunks — `documents.meta.figures` was written but the chunker minted"
                    " nothing from it. The usual cause is workers running the code they LOADED"
                    " (CLAUDE.md): restart the pool and verify the unit count, then re-run the"
                    " affected documents" + frame_note
                ),
            )
        ]
    return [
        CheckResult(
            check_id="figures.recovery",
            plane=PLANE,
            status=OK,
            measured=measured,
            evidence=_EVIDENCE,
            detail=(
                f"{judged} judged figure-bearing documents ({len(excluded)} excluded as"
                f" non-wiring), {measured['figures_total']} figures,"
                f" {measured['visual_chunks_total']} visual chunks; "
                f"{measured['documents_with_figure_text_spans']} carry figure-text spans"
                " (report-only — a §6.1 refusal legitimately writes none)" + frame_note
            ),
        )
    ]
