"""E7 / A8 (OI-252) — the figure-drop census.

ONE check, ``figures.drop_census``: how many documents dropped graphics instead of
recovering them as figures, and how many dropped more than
``[figures].drop_warn_per_doc``.

**Its source is bound by the design (§3), and the binding is about COST.** The census
asks a corpus-wide question — *which documents are over the per-document warn line?* —
and asked of ``km.audit_log`` that is ``WHERE action = 'ingest.graphics_dropped'`` over
the whole table with no natural bracket, which is exactly the shape OI-201 forbids on
this box. So it reads the STORED INTEGER ``documents.meta.graphics_dropped_n`` over
``km.documents`` (≤ 1,500 rows under the S26 cap — bounded by document count, needing no
``audit_log`` index at all), with ``jsonb_array_length`` of the uncapped array as the
fallback for documents written before the key existed. The per-graphic audit rows stay
what they are for: the per-document FORENSIC read, which IS ``id``-bracketable through
that document's job window. Two readers, two sources, one of them cheap by construction.
``test_drop_census_reads_documents_meta_not_the_audit_log`` pins it.

**The WARN reads LOSS reasons only** (OI-576 P1, session 142 lane psp-nv2; S119 alerts plan §3.3). A drop
whose reason is a DESIGNED outcome (a never-fetched remote ``<img>``, no raster part, below the size floor,
decorative — the reasons the ledger event already records as ``info``, S119 row C2) is counted and named but
never moves the status; only the reasons that mean the pipeline MEANT to keep a graphic and could not
(:data:`LOSS_REASONS`: render-failed, per-doc-cap, box-unusable, vector-too-complex) count against
``drop_warn_per_doc``. A stored count with no per-graphic array cannot be shown designed, so it counts as loss.
Before this the line WARNed on volume of ANY reason and so read WARN on every real store (137 documents
pre-reset), which is the amber glyph that has stopped meaning "look here" (OI-576).

**Advisory, never FAIL** (design §3 L0 item 5). Some drops are the system working as
ruled: a remote html ``<img>`` is never fetched (NFR-1 / OI-47), so a corpus of web
captures renders a standing non-zero census — WARN with the reason named, not a red
pre-flight. What the line is FOR is a CHANGE: a document class that suddenly starts
dropping everything is a wiring break, and before A8 it was invisible.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from km.common.degradations import census_scope
from km.health.context import HealthContext
from km.health.types import OK, UNKNOWN, WARN, CheckResult

__all__ = ["CHECK_IDS", "LOSS_REASONS", "PLANE", "check_drop_census"]

PLANE = "pipeline"

CHECK_IDS: tuple[str, ...] = ("figures.drop_census",)

#: ``km.ingest.figures.LOSS_REASONS`` (lockstep-pinned by test; importing the ingest module here would load the
#: figure pipeline into every health run). The ONLY reasons the WARN counts.
LOSS_REASONS: tuple[str, ...] = (
    "render-failed",
    "per-doc-cap",
    "box-unusable",
    "vector-too-complex",
)

#: Per document: ``n`` = every drop (the stored int, the uncapped array as the pre-key fallback) and ``loss`` =
#: the array's entries with a LOSS reason, or ``n`` itself when there is no array (unprovable = loss).
_PER_DOC = (
    "SELECT doc_id, filename, " + census_scope.live_doc_predicate() + " AS live, n,"
    "       CASE WHEN has_arr THEN (SELECT count(*) FROM jsonb_array_elements(arr) e"
    "                                WHERE e->>'reason' = ANY(:loss)) ELSE n END AS loss"
    "  FROM (SELECT doc_id, filename, status, meta,"
    "               jsonb_typeof(meta->'graphics_dropped') = 'array' AS has_arr,"
    "               CASE WHEN jsonb_typeof(meta->'graphics_dropped') = 'array'"
    "                    THEN meta->'graphics_dropped' ELSE '[]'::jsonb END AS arr,"
    "               COALESCE((meta->>'graphics_dropped_n')::int,"
    "                        jsonb_array_length(COALESCE(meta->'graphics_dropped', '[]'::jsonb))) AS n"
    "          FROM km.documents) x"
)

#: The stored int first, the uncapped array only as the pre-key fallback. `documents` is
#: bounded by document count, so no index is needed and none is earned by this reader —
#: the deliberate deferral of the §3 partial index rests on exactly this query.
#: OI-720 (session 136): the census counts LIVE documents (``census_scope``); the same four
#: figures over rejected / superseded documents ride beside them (``x_*``) so the exclusion is
#: named, never silent. STORE-W: 4 of the 5 worst documents were rejected ones.
_CENSUS_SQL = text(
    "SELECT count(*) FILTER (WHERE live AND n > 0) AS docs_with_drops,"
    "       count(*) FILTER (WHERE live AND n > :warn) AS docs_over_warn,"
    "       COALESCE(sum(n) FILTER (WHERE live), 0) AS n_dropped,"
    "       COALESCE(max(n) FILTER (WHERE live), 0) AS worst,"
    "       COALESCE(sum(loss) FILTER (WHERE live), 0) AS loss_dropped,"
    "       count(*) FILTER (WHERE live AND loss > :warn) AS docs_over_warn_loss,"
    "       COALESCE(max(loss) FILTER (WHERE live), 0) AS worst_loss,"
    "       count(*) FILTER (WHERE NOT live AND n > 0) AS x_docs_with_drops,"
    "       count(*) FILTER (WHERE NOT live AND n > :warn) AS x_docs_over_warn,"
    "       COALESCE(sum(n) FILTER (WHERE NOT live), 0) AS x_n_dropped"
    "  FROM (" + _PER_DOC + ") d"
)

#: The offenders, for the detail line: LIVE documents over the line on LOSS drops. LIMITed, ordered by loss.
_WORST_SQL = text(
    "SELECT doc_id::text AS doc_id, filename, n, loss FROM (" + _PER_DOC + ") d"
    " WHERE live AND loss > :warn ORDER BY loss DESC, n DESC LIMIT 5"
)

_EVIDENCE = (
    "km.documents.meta.graphics_dropped_n (stored int; jsonb_array_length fallback) — NOT"
    " km.audit_log, whose action-filtered corpus-wide scan is the OI-201 cost shape"
    " (A8 design §3). The per-graphic audit rows are the per-document forensic read."
)


def drop_warn_per_doc(cfg: Any) -> int:
    """``[figures].drop_warn_per_doc``, defaulted like the ingest side."""
    from km.ingest.figures import figure_config

    return int(figure_config(getattr(cfg, "toml", {}) or {})["drop_warn_per_doc"])


def check_drop_census(ctx: HealthContext) -> list[CheckResult]:
    """The census. WARN over the per-document line; UNKNOWN when the read fails."""
    warn = drop_warn_per_doc(ctx.cfg)
    try:
        # `bound()` is INSIDE the try: it is itself a statement against the same
        # connection, so a cluster that cannot even take `SET LOCAL` must render UNKNOWN
        # like any other failed read rather than crashing the whole snapshot.
        ctx.bound()
        row = (
            ctx.conn.execute(_CENSUS_SQL, {"warn": warn, "loss": list(LOSS_REASONS)})
            .mappings()
            .one()
        )
    except Exception as exc:  # a reporting surface that crashes reports nothing
        return [
            CheckResult(
                check_id="figures.drop_census",
                plane=PLANE,
                status=UNKNOWN,
                measured={"error": type(exc).__name__},
                evidence=_EVIDENCE,
                detail=f"census read FAILED — {type(exc).__name__}",
            )
        ]
    measured: dict[str, Any] = {
        "docs_with_drops": int(row["docs_with_drops"]),
        "docs_over_warn": int(row["docs_over_warn"]),
        "graphics_dropped": int(row["n_dropped"]),
        "worst_doc_drops": int(row["worst"]),
        "loss_dropped": int(row["loss_dropped"]),
        "docs_over_warn_loss": int(row["docs_over_warn_loss"]),
        "worst_doc_loss": int(row["worst_loss"]),
        "loss_reasons": list(LOSS_REASONS),
        "drop_warn_per_doc": warn,
        census_scope.SCOPE_KEY: census_scope.SCOPE_LIVE,
        census_scope.EXCLUDED_KEY: {
            "docs_with_drops": int(row["x_docs_with_drops"]),
            "docs_over_warn": int(row["x_docs_over_warn"]),
            "graphics_dropped": int(row["x_n_dropped"]),
        },
    }
    excluded_note = census_scope.excluded_clause(
        int(row["x_docs_with_drops"]), "document(s) with dropped graphics"
    )
    if not measured["docs_with_drops"]:
        return [
            CheckResult(
                check_id="figures.drop_census",
                plane=PLANE,
                status=OK,
                measured=measured,
                evidence=_EVIDENCE,
                detail="no document has dropped a graphic" + excluded_note,
            )
        ]
    if not measured["docs_over_warn_loss"]:
        designed = measured["graphics_dropped"] - measured["loss_dropped"]
        over = (
            f"; {measured['docs_over_warn']} document(s) over {warn} on volume, none LOST over it"
            f" ({designed} designed outcome(s): never-fetched remote <img>, no raster part, below the"
            " size floor, decorative)"
            if measured["docs_over_warn"]
            else f"; none over {warn}"
        )
        return [
            CheckResult(
                check_id="figures.drop_census",
                plane=PLANE,
                status=OK,
                measured=measured,
                evidence=_EVIDENCE,
                detail=(
                    f"{measured['graphics_dropped']} graphics dropped across "
                    f"{measured['docs_with_drops']} document(s), {measured['loss_dropped']} of them"
                    f" LOST ({'/'.join(LOSS_REASONS)}){over}"
                )
                + excluded_note,
            )
        ]
    worst = [
        dict(r)
        for r in ctx.conn.execute(_WORST_SQL, {"warn": warn, "loss": list(LOSS_REASONS)}).mappings()
    ]
    measured["worst"] = worst
    named = ", ".join(f"{r['filename']} ({r['loss']} lost of {r['n']})" for r in worst)
    return [
        CheckResult(
            check_id="figures.drop_census",
            plane=PLANE,
            status=WARN,
            measured=measured,
            evidence=_EVIDENCE,
            # Advisory by design: a remote <img> drop is the NFR-1 rule working, so the
            # remedy is a look at WHICH kinds, never a lever.
            detail=(
                f"{measured['docs_over_warn_loss']} document(s) over {warn} LOST graphics"
                f" ({'/'.join(LOSS_REASONS)}) — worst: {named}. Read the kinds and reasons in"
                " documents.meta.graphics_dropped (designed drops — a never-fetched remote <img>,"
                " NFR-1/OI-47 — are counted apart and never WARN)" + excluded_note
            ),
        )
    ]
