"""Shared anti-duplication lookups for the entity-resolution producers (OI-110).

Both the ``resolve`` stage and the ``relate`` stage decide-and-mint, but historically only
``resolve`` had anti-duplication guards. ``relate`` reimplemented the decide flow with NEITHER,
producing ~90% of a queue full of duplicate provisionals (287 duplicated casefold names from 11
documents, with an observed 3-4-copy runaway). These helpers are the SINGLE query each — imported
by both stages so the SQL can never fork.

Every function runs on the caller's connection inside the caller's transaction (a plain read on
the stage connection — the one-transaction-per-stage guarantee is preserved).
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import text

from km.claims.entity_lint import mint_twin_key
from km.claims.translit import name_forms, romanised_name
from km.graph.contract.fragments import evidence_docs, retired_predicate, standing_predicate

#: OI-1087: the ``match`` out-parameter values of the two dedup lookups below. ``exact`` is the
#: verbatim (case-insensitive) surface the lookups always matched; ``format_variant`` is the same
#: name written with a format separator where the other has a space (or a stray bidi mark) —
#: :func:`km.claims.entity_lint.mint_twin_key` equal, verbatim different. Callers stamp the latter
#: on the bind row (``dedup_match``) so the census can tell it from an exact re-encounter.
MATCH_EXACT = "exact"
MATCH_FORMAT_VARIANT = "format_variant"


def stamp_dedup_match(row: dict, match: list[str]) -> dict:
    """OI-1087: stamp ``ref.dedup_match`` on a dedup bind row ONLY when the prior provisional was
    found through a format variant of the surface (:data:`MATCH_FORMAT_VARIANT`); an exact
    re-encounter's row keeps its pre-OI-1087 shape byte for byte. Used by resolve and relate."""
    if match and match[0] == MATCH_FORMAT_VARIANT:
        row["ref"]["dedup_match"] = MATCH_FORMAT_VARIANT
    return row


#: OI-1087: the format-variant fallback of AC-5. pg_trgm reads every format separator as a word
#: break (measured on km, C.UTF-8: ZWNJ / RLM / space variants score similarity 1.0), so the GIN
#: trigram index on ``alias`` finds every variant; ``similarity = 1`` narrows the rows to equal
#: trigram SETS and :func:`mint_twin_key` (Python, the one definition) decides. Bounded: equal
#: trigram sets of one language's provisional aliases are a handful.
_PROVISIONAL_VARIANT_SQL = text(
    "SELECT e.entity_id, a.alias FROM km.entities e "
    "JOIN km.entity_aliases a ON a.entity_id = e.entity_id "
    f"WHERE e.status = 'provisional' AND e.resolver_version IS NOT NULL AND {standing_predicate('e')} "
    "  AND a.language = :l AND a.alias % :s AND similarity(a.alias, :s) >= 1 "
    "ORDER BY e.entity_id, a.alias LIMIT 200"
)

#: OI-156 + OI-170 pre-accept-veto input: every FORM the entity answers to, plus its stored
#: identifiers (`{"part_no": [...]}` — the signal that was harvested, persisted and never
#: compared, oi170-root-cause §3.1). Lives here for the same reason the dedup lookups do: BOTH
#: stages run the veto, so the SQL must not fork.
_ENTITY_FORMS_SQL = text(
    "SELECT e.canonical_name, e.identifiers, "
    "       COALESCE(array_agg(a.alias) FILTER (WHERE a.alias IS NOT NULL), '{}') AS aliases "
    "  FROM km.entities e "
    "  LEFT JOIN km.entity_aliases a ON a.entity_id = e.entity_id "
    " WHERE e.entity_id = :e "
    " GROUP BY e.canonical_name, e.identifiers"
)


def entity_forms(conn, entity_id: UUID) -> tuple[list[str], dict]:
    """``(canonical_name + aliases, identifiers)`` for a veto target; a Cyrillic name is followed by its romanised form
    (:func:`km.claims.translit.name_forms`), through which a Latin surface is compared with it.

    Empty names = the candidate could not be assessed → the vetoes are no-ops (vetoing on the
    ABSENCE of information would divert every bind). ``getattr`` defaults rather than attribute
    access: a guard/observability input must never be able to raise inside a stage transaction.
    """
    row = conn.execute(_ENTITY_FORMS_SQL, {"e": entity_id}).first()
    if row is None:
        return [], {}
    names = [
        *name_forms(getattr(row, "canonical_name", None) or ""),
        *(getattr(row, "aliases", None) or []),
    ]
    return [n for n in names if n], (getattr(row, "identifiers", None) or {})


#: Name-similarity ceiling below which a byte-identical embedding is reported as a collapse twin.
COLLAPSE_NAME_SIM_MAX = 0.3


def embedding_fingerprint_sql(expr: str) -> str:
    """SQL for the signed-zero-canonical md5 fingerprint of a pgvector expression.

    ``expr`` is interpolated into SQL verbatim: callers pass SQL literals (a column name or a
    bind-parameter cast), never user input — the only callers are this module's own constants.

    MUST stay byte-identical to the expression indexed by ``entities_desc_emb_md5``
    (migration 0023) — the planner matches an expression index syntactically, so any drift
    silently drops the index and restores the 66 minutes of full-table scanning G5 removed.
    ``tests/integration/test_migration_0023.py`` pins this function and the migration together.

    The two ``replace`` calls canonicalise a rendered negative zero (interior ``-0,`` and
    tail ``-0]``; ``[-0,`` is the interior form) because pgvector holds ``-0.0 = 0.0`` TRUE
    while rendering them differently — without this, fingerprint equality would be strictly
    narrower than vector equality and the probe would silently miss twins.
    """
    return f"md5(replace(replace({expr}::text, '-0,', '0,'), '-0]', '0]'))"


#: OI-110 C5 embedding-collapse canary (gate finding G5). A fresh mint whose description embedding
#: is byte-identical to an existing entity with a DISSIMILAR canonical name is the §8 serving
#: anomaly surfacing in persisted state. Detection only — it never blocks the mint.
#:
#: Two arms, deliberately: the fingerprint arm is the index lookup, and the retained
#: ``description_embedding = CAST(:v AS vector)`` arm keeps the semantics exactly those of the
#: pre-0023 single-arm predicate (it rejects any md5 collision). Because the fingerprint is
#: signed-zero-canonical the arms agree on every non-NaN vector, so the pair is equivalent to the
#: old predicate in BOTH directions, not just the no-false-positive one.
_COLLAPSE_PROBE_SQL = text(
    "SELECT entity_id, canonical_name, greatest(similarity(canonical_name, :name), "
    "       similarity(canonical_name, :roman), "  # a twin whose name is Latin (or from before OI-1395)
    "       (SELECT similarity(a.alias_translit, :roman) FROM km.entity_aliases a "
    "         WHERE a.entity_id = entities.entity_id AND a.alias = entities.canonical_name)) AS sim "
    "  FROM km.entities "
    f" WHERE {embedding_fingerprint_sql('description_embedding')} "
    f"     = {embedding_fingerprint_sql('CAST(:v AS vector)')} "
    "   AND description_embedding = CAST(:v AS vector) "
    " LIMIT 1"
)


def detect_embedding_collapse(
    conn, *, vector_literal: str | None, name: str, entity_id: UUID | str
) -> dict | None:
    """OI-110 C5: does this mint's description embedding byte-match an EXISTING entity carrying a
    dissimilar canonical name? Returns the twin row for the audit trail, else ``None``.

    Detection only — the caller mints regardless. ``vector_literal`` is the pgvector input
    literal (falsy = no embedding = nothing to probe). Probe BEFORE the INSERT so the mint
    cannot match itself; ``entity_id`` is still compared, because a re-run may already have
    persisted this very row.
    """
    if not vector_literal:
        return None
    twin = conn.execute(
        _COLLAPSE_PROBE_SQL, {"v": vector_literal, "name": name, "roman": romanised_name(name)}
    ).first()
    if (
        twin is not None
        and str(twin.entity_id) != str(entity_id)
        and float(twin.sim) < COLLAPSE_NAME_SIM_MAX
    ):
        return {"entity_id": twin.entity_id, "canonical_name": twin.canonical_name}
    return None


class StaleBindTarget(RuntimeError):
    """A thing chosen in prepare was retired or merged away before this commit took its lock (OI-1275)."""


#: the targets that are no ordinary subject: stale (retired or merged), or else a holder (what the standing predicate
#: stops beside a retired row). A holder is ONE document's (H-1): one that only OTHER documents have evidence on is
#: stale for this one.
_STALE_TARGET_SQL = text(
    "SELECT q.entity_id, q.stale, q.foreign_holder FROM (SELECT e.entity_id,"
    f" (e.status = 'merged' OR e.merged_into IS NOT NULL OR COALESCE({retired_predicate('e')}, false)) AS stale,"
    f" {standing_predicate('e')} AS stands,"
    f" CASE WHEN {standing_predicate('e')} THEN false ELSE EXISTS ({evidence_docs('e')})"
    f" AND NOT EXISTS (SELECT 1 FROM ({evidence_docs('e')}) x WHERE x.doc_id = CAST(:d AS uuid)) END AS foreign_holder"
    " FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))) q WHERE q.stale OR NOT q.stands"
)


def require_bindable(
    conn, doc_id: UUID | str, targets: Iterable[UUID | str], minted: Iterable[UUID | str]
) -> set[str]:
    """With the graph off a planned bind is asked again AFTER its advisory lock, before any write (OI-1275, M1 of
    REVIEW-RETDEDUP): a removal that ran between this job's prepare and its commit may have retired the thing, and its
    row and id stay. ``minted`` are the ids this commit inserts itself. A stale one raises: the job's retry prepares
    afresh and mints. A 'holder' of ``doc_id`` itself is never refused (the in-document arm would choose it again): it
    keeps its facts, and its id is RETURNED, for the caller to write it no alias row (OI-1276; H-2). Another document's
    holder is refused like a retired row (H-1): no lookup across documents offers a holder, so the retry mints."""
    want = {str(t) for t in targets} - {str(m) for m in minted}
    if not want:
        return set()
    rows = conn.execute(_STALE_TARGET_SQL, {"ids": sorted(want), "d": str(doc_id)}).all()
    stale = sum(1 for r in rows if r.stale or r.foreign_holder)
    if stale:
        raise StaleBindTarget(
            f"{stale} of {len(want)} planned bind target(s) were retired, merged or made another document's "
            "holder since prepare: prepare again"
        )
    return {str(r.entity_id) for r in rows}


def existing_provisional_mint(
    conn, surface: str, language: str, *, match: list[str] | None = None
) -> UUID | None:
    """AC-5 idempotency (T7-DA-3): an earlier pass on this EXACT surface may have resolver-minted a
    PROVISIONAL entity (low-conf, middle-band, or the >=2-high LLM-NEW band). On re-run
    ``block_candidates`` surfaces it at exact-alias score 1.0, but the NEW path would otherwise mint
    AGAIN (a Global-constraint-7 byte-stability violation). Resolve deterministically to that prior
    provisional instead of minting a duplicate.

    OI-1087 (session 143): when no alias matches verbatim, a prior provisional whose alias is the
    same name with a format separator in place of a space (:func:`mint_twin_key` equal) is taken
    instead: an identical spelling would have deduped here, so a format variant minting a third
    twin is a spelling defect, not a resolver judgement (on km at the e-Final most cross-document
    twins came from relate's two-high fallback seeing an earlier twin pair). The exact match
    always wins.
    ``match`` (optional) receives :data:`MATCH_EXACT` or :data:`MATCH_FORMAT_VARIANT`."""
    row = conn.execute(
        text(
            "SELECT e.entity_id FROM km.entities e "
            "JOIN km.entity_aliases a ON a.entity_id = e.entity_id "
            f"WHERE e.status = 'provisional' AND e.resolver_version IS NOT NULL AND {standing_predicate('e')} "
            "  AND lower(a.alias) = lower(:s) AND a.language = :l "
            "ORDER BY e.entity_id LIMIT 1"
        ),
        {"s": surface, "l": language},
    ).first()
    if row is not None:
        if match is not None:
            match.append(MATCH_EXACT)
        return row.entity_id
    want = mint_twin_key(surface)
    if not want:
        return None
    for r in conn.execute(_PROVISIONAL_VARIANT_SQL, {"s": surface, "l": language}).all():
        if mint_twin_key(r.alias) == want:
            if match is not None:
                match.append(MATCH_FORMAT_VARIANT)
            return r.entity_id
    return None


def existing_divert_mint(
    conn,
    surface: str,
    language: str,
    left_entity_id: UUID | str,
    *,
    match: list[str] | None = None,
) -> UUID | None:
    """Divert-dedup (OI-110 C3): a homonym divert deliberately bypasses AC-5 dedup (it must NOT be
    swallowed into a prior provisional — that would be the exact false-merge the guard prevents), so
    an unguarded divert re-mints a fresh provisional on every re-encounter (the observed 3-4-copy
    runaway). Instead, reuse the provisional a PRIOR divert already minted for the SAME
    ``(casefold surface, left_entity_id)`` if it is still provisional — capping a homonym family at
    2 (the pair still awaits a human; split-over-merge is preserved) rather than N.

    Matched via the ``entity_merge`` review items a divert files (their ``right_entity_id`` is
    the prior divert's provisional). ``surface`` is compared case-insensitively; ``left_entity_id``
    exactly. twin_sweep's ``surface = null`` refs can never match a ``lower(:s)`` comparison.

    **Session 39 / Package 2, 2d site 2 — the anchor is widened to survive MACHINE closes.**
    The predicate used to be ``status='open'`` only, so any machine close of the (4,219 live)
    open homonym_divert items removed the anchor and resurrected the runaway wholesale. It now
    matches ``open OR (auto_resolved AND decided_by LIKE 'system:%')``. Three deliberate
    boundaries:

    * **HUMAN closes keep today's semantics** — a ``status='decided'`` item releases the anchor
      and a re-encounter takes the normal path. Out of scope for this package, pinned by test so
      it stays a recorded choice rather than drift.
    * **The ``e.status='provisional'`` join stays**: if the plane MERGED the provisional away the
      anchor correctly dissolves. So it does when the provisional was RETIRED or stands as a HOLDER (OI-1275): a
      retirement leaves ``status`` alone and its review close is a machine close, so the two conditions above kept a
      retired row as the anchor, and a document submitted again put its facts on a row no reader lists.
    * **Erosion consequence (MJ-4 / D10):** after a machine reject-close, re-encounters bind
      silently to the provisional with NO new review item and no recall channel (twin_sweep
      excludes alias-overlap pairs). Correct under split-over-merge, and the reason the
      adjudication campaign rule is that alias/translit-overlap pairs route to the merge tier or
      to a human and are NEVER reject-closed.
    """
    row = conn.execute(
        text(
            "SELECT (ri.ref->>'right_entity_id')::uuid AS rid "
            "  FROM km.review_items ri "
            "  JOIN km.entities e ON e.entity_id = (ri.ref->>'right_entity_id')::uuid "
            " WHERE ri.kind = 'entity_merge' "
            "   AND (ri.status = 'open' "
            "        OR (ri.status = 'auto_resolved' AND ri.decided_by LIKE 'system:%')) "
            "   AND lower(ri.ref->>'surface') = lower(:s) "
            "   AND ri.ref->>'left_entity_id' = :l "
            f"   AND e.status = 'provisional' AND {standing_predicate('e')} "
            " ORDER BY ri.created_at, ri.item_id LIMIT 1"
        ),
        {"s": surface, "l": str(left_entity_id)},
    ).first()
    if row is not None:
        if match is not None:
            match.append(MATCH_EXACT)
        return row.rid
    # OI-1087: the same anchor for a FORMAT VARIANT of the surface (mint_twin_key equal). The
    # rows are already narrowed to ONE left entity's open/machine-closed divert items, so the
    # Python key reads them all; the exact match above always wins.
    want = mint_twin_key(surface)
    if not want:
        return None
    for r in conn.execute(_DIVERT_VARIANT_SQL, {"l": str(left_entity_id)}).all():
        if r.surface is not None and mint_twin_key(r.surface) == want:
            if match is not None:
                match.append(MATCH_FORMAT_VARIANT)
            return r.rid
    return None


_DIVERT_VARIANT_SQL = text(
    "SELECT (ri.ref->>'right_entity_id')::uuid AS rid, ri.ref->>'surface' AS surface "
    "  FROM km.review_items ri "
    "  JOIN km.entities e ON e.entity_id = (ri.ref->>'right_entity_id')::uuid "
    " WHERE ri.kind = 'entity_merge' "
    "   AND (ri.status = 'open' "
    "        OR (ri.status = 'auto_resolved' AND ri.decided_by LIKE 'system:%')) "
    "   AND ri.ref->>'left_entity_id' = :l "
    f"   AND e.status = 'provisional' AND {standing_predicate('e')} "
    " ORDER BY ri.created_at, ri.item_id LIMIT 500"
)
