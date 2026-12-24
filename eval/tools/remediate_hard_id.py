#!/usr/bin/env python3
"""Hard-identifier over-collapse REMEDIATION (session 16b, plan Task 2).

WHY THIS EXISTS
---------------
`entities.identifiers` is frozen at mint (`resolve.py:461-494` is the only writer), so the
Task-1 code fix — which stops the hard-id arm from binding on non-anchored identifier kinds —
does NOT undo the damage already in the store: ~647 entities still carry identifier tokens
harvested from evidence QUOTES (`{"part_no": ["COVID-19"]}` on a vaccine that then absorbed
262 surfaces), and every false bind upserted the absurd surface as an ALIAS, which is a
permanent trgm-1.0 attractor that would re-hijack through the guard-free two-high LLM path
even with the arm fixed. This tool removes both, then re-drives `resolve` over the SAME
staged extractions so the fixed arm re-decides every binding at ZERO extract-LLM cost.

THREE PHASES, each separately dry-runnable and audited
------------------------------------------------------
1. ``scrub``  — (a) strip non-allowlisted identifier kinds from non-merged entities, one
                ``entity.identifier_scrub`` audit row per entity carrying the removed payload
                (**the audit row IS the undo record** — see ``--revert-scrub``);
                (b) delete PROVABLY-ACCRETED aliases on those same entities, with a
                translit-aware similarity veto, one ``entity.alias_scrub`` audit row each.
                Canonical names, descriptions, status and merged_* are NEVER touched — that
                is adjudication territory (invariant 3).
2. ``replay`` — per affected doc, in ONE transaction: ``teardown_claim_layer`` (preserves
                ``km.chunk_extractions``) + enqueue ``resolve`` carrying the doc's RECOVERED
                saturation ``run_id``.
3. ``verify`` — post-replay report against the pre-replay census.

WEIGHT DISTRIBUTION (review m7): the ALIAS scrub + the Task-1 code fix are what protect the
replay. The identifier scrub is hygiene plus the derivation basis for the affected-doc list.

THE TWO CRITICAL INVARIANTS THIS TOOL IS BUILT AROUND
-----------------------------------------------------
* **C1 — the replay MUST carry the saturation run_id.**
  ``km.claim_sightings.exemplar_claim_id`` is ``ON DELETE CASCADE`` (migration 0012:39), so
  the teardown destroys the doc's saturation evidence; a replay whose resolve payload has no
  ``run_id`` skips ``_apply_sightings`` (resolve.py:1391-1392, :1527-1528) and would silently
  promote every single-sighting advisory claim to canonical. :func:`recover_run_id` recovers
  it per doc from ``km.extraction_passes`` (cross-checked against
  ``chunk_extractions.group_meta``); a doc with NO recoverable run_id is **SKIPPED and
  reported**, never replayed.
* **C2 — the alias scrub covers ALL scrubbed entities, not just the magnets.** The contagion
  reaches below the 7-surface threshold (``Ilia Toli`` carries alias ``AES-128``; ``Fujisaki``
  carries ``RSAES-OAEP``; ``Phil Hill`` carries ``TR-58``). Deletion requires PROOF of
  accretion plus a translit-aware similarity veto that protects OI-71's legitimate
  cross-script aliases (``МГТ-70`` on ``MGT-70``).

USAGE
-----
    source .venv/bin/activate; set -a; . /etc/km/env; set +a
    python eval/tools/remediate_hard_id.py --actor <name>                       # dry run, all
    python eval/tools/remediate_hard_id.py --actor <name> --phase scrub --apply
    python eval/tools/remediate_hard_id.py --actor <name> --phase replay --apply --max-docs 10
    python eval/tools/remediate_hard_id.py --actor <name> --phase verify
    python eval/tools/remediate_hard_id.py --actor <name> --revert-scrub --apply   # undo

``--dry-run`` is the DEFAULT and writes NOTHING (the dry run additionally executes inside a
transaction that is rolled back, so even a bug cannot leak a write). ``--actor`` is
mandatory: every write is attributed. The tool acts on whatever DSN ``KM_DATABASE_URL``
carries — it is developed and tested against ``km_test`` and EXECUTED against live ``km`` by
the orchestrator, after the Task-1 fix is deployed and the workers restarted.

NUMBERS ARE DERIVED, NEVER ASSERTED (review M2). Nothing here compares against a hardcoded
expectation; the report prints what the live database says.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from km.claims.fa_key import fa_alias_columns  # noqa: E402
from km.claims.reextract import teardown_claim_layer  # noqa: E402
from km.claims.translit import han_pinyin  # noqa: E402
from km.orchestrator.core import enqueue  # noqa: E402

try:  # Task 1 owns the allowlist; this is the single source of truth once it lands.
    from km.claims.hardid import HARD_BINDING_KINDS
except ImportError:  # pragma: no cover - only until Task 1 merges
    # M1: the ONLY keyword-anchored kinds in hardid.py. `contract_line` is anchored but
    # inherently non-unique ("CLAUSE 5.1" recurs across contracts) -> excluded BY NAME.
    HARD_BINDING_KINDS = frozenset({"gost", "iso", "ieee"})

try:
    from km.claims.hardid import normalize_identifier
except ImportError:  # pragma: no cover
    normalize_identifier = None  # type: ignore[assignment]

#: C2 veto floor. An alias whose trigram similarity to the canonical name — in ANY of its
#: three forms (raw / GOST translit / BGN-PCGN translit_en) — reaches this is NEVER deleted.
#: 0.3 is pg_trgm's default show_limit and the same floor the Task-1 arm uses.
ALIAS_SIMILARITY_VETO = 0.3

DEFAULT_OUT_DIR = REPO_ROOT / "docs" / "progress" / "session-16"

# The SQL-side mirror of hardid.normalize_identifier (collapse inner whitespace, en-dash ->
# hyphen, upper-case). Applied to BOTH sides of every token containment test so a live
# en-dash-typeset quote still matches its normalized identifier token.
_NORM = "upper(regexp_replace(translate({expr}, '–', '-'), '\\s+', ' ', 'g'))"


def _norm_token(raw: str) -> str:
    """Python-side mirror of the SQL ``_NORM`` expression (and of
    ``hardid.normalize_identifier``, which it delegates to when importable)."""
    if normalize_identifier is not None:
        return normalize_identifier(raw)
    import re

    return re.sub(r"\s+", " ", raw).strip().replace("–", "-").upper()


@contextmanager
def _no_txn():
    """Null transaction scope — the caller already owns one (tests, or a dry run)."""
    yield


@contextmanager
def _commit_scope(conn):
    """A real commit-as-you-go transaction scope, tolerant of SQLAlchemy 2.0 AUTOBEGIN.

    Every phase DERIVES its work with reads before it writes, and in SQLAlchemy 2.0 the first
    of those reads implicitly begins a transaction on the Connection — so a bare
    ``conn.begin()`` here raises ``InvalidRequestError: This connection has already initialized
    a SQLAlchemy Transaction``. (Caught by the km_test end-to-end --apply smoke; the rolled-back
    integration fixture cannot reach this path.) Adopt the autobegun transaction when there is
    one, otherwise open a fresh one; commit on clean exit, roll back on error.
    """
    trans = conn.get_transaction() or conn.begin()
    try:
        yield
    except Exception:
        trans.rollback()
        raise
    trans.commit()


# ---------------------------------------------------------------------------
# shared SQL fragments
# ---------------------------------------------------------------------------
#: Entities in scope for the scrub: non-merged, carrying at least one non-allowlisted kind.
_SCRUB_TARGET_SQL = text(
    """
    SELECT entity_id, canonical_name, identifiers
      FROM km.entities
     WHERE status <> 'merged'
       AND EXISTS (SELECT 1 FROM jsonb_object_keys(identifiers) k
                    WHERE NOT (k = ANY(:allow)))
     ORDER BY entity_id
    """
)

#: The scrub's own audit trail, replayed as data. Needed because after an --apply scrub the
#: live criterion above no longer matches those entities, yet the alias scrub and the replay
#: must still cover them — so the phases are order-independent and each can be run on its own.
#: (A SECOND --phase replay --apply would tear the same docs down again, which is wasteful but
#: not destructive: the staged extractions are preserved and resolve re-runs. It is not a no-op.)
_SCRUB_AUDIT_SQL = text(
    "SELECT ref FROM km.audit_log WHERE action = 'entity.identifier_scrub' ORDER BY id"
)


def _split_identifiers(identifiers: dict) -> tuple[dict, dict]:
    """-> (removed, kept). Non-allowlisted kinds are removed wholesale; allowlisted kinds are
    untouched (review m2: a quote-harvested ALLOWLISTED token survives by design — the Task-1
    ambiguity guard + similarity divert carry it, and the verify phase counts the residual)."""
    removed = {k: v for k, v in (identifiers or {}).items() if k not in HARD_BINDING_KINDS}
    kept = {k: v for k, v in (identifiers or {}).items() if k in HARD_BINDING_KINDS}
    return removed, kept


def _tokens_of(removed: dict) -> list[str]:
    """Normalized token strings across every removed kind (arrays only; a non-array value is
    ignored rather than guessed at)."""
    out: set[str] = set()
    for values in removed.values():
        if isinstance(values, list):
            out.update(_norm_token(str(v)) for v in values if str(v).strip())
    return sorted(out)


def _audit(conn, actor: str, action: str, ref: dict) -> int:
    return conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) "
            "VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
        ),
        {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
    ).scalar_one()


# ---------------------------------------------------------------------------
# phase 1a — identifier scrub
# ---------------------------------------------------------------------------
def scrub_identifiers(conn, *, actor: str, apply: bool = False, txn=None) -> dict:
    """Strip non-allowlisted identifier kinds from every non-merged entity that carries one.

    One ``entity.identifier_scrub`` audit row per entity holds ``{entity_id, canonical_name,
    removed, kept}`` — the removed payload IS the undo record (:func:`revert_identifier_scrub`
    replays it). Returns a report; writes only when ``apply``.
    """
    txn = txn or _no_txn
    rows = conn.execute(_SCRUB_TARGET_SQL, {"allow": sorted(HARD_BINDING_KINDS)}).mappings().all()
    report: dict = {
        "phase": "scrub_identifiers",
        "applied": bool(apply),
        "entities": 0,
        "tokens": 0,
        "kinds": {},
        "rows": [],
    }
    plans = []
    for r in rows:
        removed, kept = _split_identifiers(dict(r["identifiers"] or {}))
        if not removed:
            continue
        tokens = _tokens_of(removed)
        plans.append((r["entity_id"], r["canonical_name"], removed, kept, tokens))
        report["rows"].append(
            {
                "entity_id": str(r["entity_id"]),
                "canonical_name": r["canonical_name"],
                "removed": removed,
                "kept": kept,
                "tokens": tokens,
            }
        )
        report["entities"] += 1
        report["tokens"] += len(tokens)
        for k in removed:
            report["kinds"][k] = report["kinds"].get(k, 0) + 1

    if not apply or not plans:
        return report

    with txn():
        for entity_id, name, removed, kept, tokens in plans:
            conn.execute(
                text(
                    "UPDATE km.entities SET identifiers = CAST(:kept AS jsonb) WHERE entity_id = :e"
                ),
                {"e": entity_id, "kept": json.dumps(kept)},
            )
            _audit(
                conn,
                actor,
                "entity.identifier_scrub",
                {
                    "entity_id": str(entity_id),
                    "canonical_name": name,
                    "removed": removed,
                    "kept": kept,
                    "tokens": tokens,
                },
            )
    return report


def revert_identifier_scrub(conn, *, actor: str, apply: bool = False, txn=None) -> int:
    """Undo path: re-merge every ``entity.identifier_scrub`` audit row's ``removed`` payload
    back onto its entity (the kept kinds are preserved). Returns the number of entities that
    would be / were restored."""
    txn = txn or _no_txn
    rows = conn.execute(_SCRUB_AUDIT_SQL).scalars().all()
    if not apply:
        return len({r["entity_id"] for r in rows})
    restored: set[str] = set()
    with txn():
        for ref in rows:
            conn.execute(
                text(
                    "UPDATE km.entities SET identifiers = identifiers || CAST(:rm AS jsonb) "
                    "WHERE entity_id = CAST(:e AS uuid)"
                ),
                {"e": ref["entity_id"], "rm": json.dumps(ref["removed"])},
            )
            restored.add(ref["entity_id"])
        _audit(conn, actor, "entity.identifier_scrub_revert", {"entities": sorted(restored)})
    return len(restored)


def revert_alias_scrub(conn, *, actor: str, apply: bool = False, txn=None) -> int:
    """Undo path for the alias half: re-insert every ``entity.alias_scrub`` audit row's removed
    alias rows verbatim (alias + language + BOTH romanizations + seen_count + resolver_version).
    ``ON CONFLICT DO NOTHING`` so a re-run, or an alias the pipeline has since re-created, is a
    no-op. Returns the number of alias rows that would be / were restored."""
    txn = txn or _no_txn
    refs = conn.execute(
        text("SELECT ref FROM km.audit_log WHERE action = 'entity.alias_scrub' ORDER BY id")
    ).scalars()
    rows = [(r["entity_id"], row) for r in refs for row in (r.get("removed") or [])]
    if not apply:
        return len(rows)
    n = 0
    with txn():
        for entity_id, row in rows:
            # Farsi FA-B4: bound once per row (review r1 LOW-4b), read only when the snapshot
            # carries no recorded value.
            fa_cols = fa_alias_columns(row["alias"], row.get("language") or "en")
            n += conn.execute(
                text(
                    "INSERT INTO km.entity_aliases (entity_id, alias, language, alias_translit, "
                    " alias_translit_en, alias_translit_pinyin, alias_key_fa, alias_translit_fa,"
                    " seen_count, resolver_version) "
                    "VALUES (CAST(:e AS uuid), :a, :l, :t, :te, :p, :kfa, :tfa, :sc, :rv) "
                    "ON CONFLICT (entity_id, alias) DO NOTHING"
                ),
                {
                    "e": entity_id,
                    "a": row["alias"],
                    "l": row.get("language") or "en",
                    "t": row.get("alias_translit"),
                    "te": row.get("alias_translit_en"),
                    # B5 (session 101): the scrub ref is a SNAPSHOT of the removed row, and rows
                    # scrubbed before migration 0049 have no pinyin key at all — so this carries a
                    # recorded value when there is one and otherwise RECOMPUTES it from the alias,
                    # which is deterministic. It is widened rather than exempted so the writer
                    # enumeration test needs no exemption list to drift.
                    "p": row.get("alias_translit_pinyin") or han_pinyin(row["alias"]),
                    # Farsi FA-B4 (migration 0070): carried when the snapshot has it, else
                    # recomputed (deterministic) — the pinyin rule above.
                    "kfa": row.get("alias_key_fa") or fa_cols["key_fa"],
                    "tfa": row.get("alias_translit_fa") or fa_cols["translit_fa"],
                    "sc": row.get("seen_count") or 1,
                    "rv": row.get("resolver_version"),
                },
            ).rowcount
        _audit(conn, actor, "entity.alias_scrub_revert", {"aliases": n})
    return n


# ---------------------------------------------------------------------------
# phase 1b — alias scrub (C2)
# ---------------------------------------------------------------------------
#: The provably-accreted alias criterion + the translit-aware veto, in ONE query.
#:
#: ``by_group`` — the investigation's 98.1% signature: the alias equals (casefold) the
#:   ``entity_surface`` of a claim bound to this entity whose own surface+quote carries one of
#:   the entity's scrubbed tokens. That is the exact shape resolve's ``(surface, doc)`` group
#:   takes when the hard-id arm hijacked it, and it is provable from stored data.
#: ``by_token`` — the alias IS one of the scrubbed tokens (normalized). Required because an
#:   alias can outlive its claims: live ``Phil Hill`` carries alias ``TR-58`` with ZERO
#:   TR-58-surfaced claims, and C2 names it as a case the scrub must cover.
#: ``sim``     — the veto: greatest similarity to the canonical name over the alias and BOTH
#:   romanizations (0019's alias_translit_en / 0001's alias_translit), lower()ed on both sides
#:   (review m1). >= ALIAS_SIMILARITY_VETO ⇒ never deleted, whatever the branches say.
_ALIAS_CANDIDATE_SQL = text(
    """
    WITH scope AS (
        SELECT CAST(s.entity_id AS uuid) AS entity_id,
               lower(e.canonical_name)   AS cname
          FROM (SELECT unnest(CAST(:entity_ids AS text[])) AS entity_id) s
          JOIN km.entities e ON e.entity_id = CAST(s.entity_id AS uuid)
    ),
    tok AS (
        SELECT CAST(t.entity_id AS uuid) AS entity_id, upper(t.token) AS tok
          FROM jsonb_to_recordset(CAST(:tokens AS jsonb)) AS t(entity_id text, token text)
    )
    SELECT a.entity_id,
           a.alias,
           greatest(
               similarity(lower(a.alias), s.cname),
               coalesce(similarity(lower(a.alias_translit), s.cname), 0),
               coalesce(similarity(lower(a.alias_translit_en), s.cname), 0)
           ) AS sim,
           EXISTS (
               SELECT 1 FROM km.claims c JOIN tok t ON t.entity_id = a.entity_id
                WHERE c.entity_id = a.entity_id
                  AND lower(c.entity_surface) = lower(a.alias)
                  AND position(t.tok in """
    + _NORM.format(expr="c.entity_surface || ' ' || c.quote")
    + """) > 0
           ) AS by_group,
           EXISTS (
               SELECT 1 FROM tok t
                WHERE t.entity_id = a.entity_id
                  AND t.tok = """
    + _NORM.format(expr="a.alias")
    + """
           ) AS by_token
      FROM km.entity_aliases a
      JOIN scope s ON s.entity_id = a.entity_id
     ORDER BY a.entity_id, a.alias
    """
)


def _scrub_scope(conn) -> tuple[list[str], list[dict]]:
    """(entity_ids, [{entity_id, token}]) for the alias scrub — the union of entities the live
    criterion still matches and those the audit log says were already scrubbed, so the phase is
    order-independent and re-runnable."""
    scope: dict[str, set[str]] = {}
    for r in conn.execute(_SCRUB_TARGET_SQL, {"allow": sorted(HARD_BINDING_KINDS)}).mappings():
        removed, _ = _split_identifiers(dict(r["identifiers"] or {}))
        scope.setdefault(str(r["entity_id"]), set()).update(_tokens_of(removed))
    for ref in conn.execute(_SCRUB_AUDIT_SQL).scalars():
        scope.setdefault(ref["entity_id"], set()).update(
            ref.get("tokens") or _tokens_of(ref.get("removed") or {})
        )
    entity_ids = sorted(scope)
    tokens = [{"entity_id": e, "token": t} for e in entity_ids for t in sorted(scope[e])]
    return entity_ids, tokens


def scrub_aliases(conn, *, actor: str, apply: bool = False, txn=None) -> dict:
    """Delete provably-accreted aliases across ALL scrubbed entities (C2), veto-protected.

    One ``entity.alias_scrub`` audit row per entity carries the full removed rows (alias +
    both romanizations + language + seen_count) — the undo record.
    """
    txn = txn or _no_txn
    entity_ids, tokens = _scrub_scope(conn)
    report: dict = {
        "phase": "scrub_aliases",
        "applied": bool(apply),
        "entities_in_scope": len(entity_ids),
        "aliases_in_scope": 0,
        "deleted": 0,
        "vetoed": 0,
        "by_group": 0,
        "by_token_only": 0,
        "rows": [],
    }
    if not entity_ids:
        return report

    cands = (
        conn.execute(
            _ALIAS_CANDIDATE_SQL,
            {"entity_ids": entity_ids, "tokens": json.dumps(tokens)},
        )
        .mappings()
        .all()
    )
    report["aliases_in_scope"] = len(cands)
    doomed: dict[str, list[dict]] = {}
    for c in cands:
        accreted = bool(c["by_group"] or c["by_token"])
        if not accreted:
            continue
        if float(c["sim"] or 0.0) >= ALIAS_SIMILARITY_VETO:
            report["vetoed"] += 1
            continue
        report["deleted"] += 1
        if c["by_group"]:
            report["by_group"] += 1
        elif c["by_token"]:
            report["by_token_only"] += 1
        row = {
            "entity_id": str(c["entity_id"]),
            "alias": c["alias"],
            "similarity": round(float(c["sim"] or 0.0), 4),
            "by_group": bool(c["by_group"]),
            "by_token": bool(c["by_token"]),
        }
        report["rows"].append(row)
        doomed.setdefault(str(c["entity_id"]), []).append(row)

    if not apply or not doomed:
        return report

    with txn():
        for entity_id, rows in doomed.items():
            removed = (
                conn.execute(
                    text(
                        "DELETE FROM km.entity_aliases WHERE entity_id = CAST(:e AS uuid) "
                        "AND alias = ANY(:a) RETURNING alias, language, alias_translit, "
                        "alias_translit_en, seen_count, resolver_version"
                    ),
                    {"e": entity_id, "a": [r["alias"] for r in rows]},
                )
                .mappings()
                .all()
            )
            _audit(
                conn,
                actor,
                "entity.alias_scrub",
                {
                    "entity_id": entity_id,
                    "removed": [dict(x) for x in removed],
                    "criteria": rows,
                    "veto": ALIAS_SIMILARITY_VETO,
                },
            )
    return report


# ---------------------------------------------------------------------------
# phase 2 — replay
# ---------------------------------------------------------------------------
def recover_run_id(conn, doc_id) -> dict:
    """Recover the doc's saturation ``run_id`` + valid-pass count (C1).

    Primary source is ``km.extraction_passes`` (the stop-rule audit trail), latest run first.
    Cross-checked against ``km.chunk_extractions.group_meta->>'run_id'`` — the run the STAGED
    payload's ``sighting_passes`` actually belong to. On the 116 live docs the two agree
    exactly; if they ever disagree the staged payload wins (threading a run_id whose votes do
    not describe the staged claims would mis-demote) and the disagreement is REPORTED, never
    swallowed. ``run_id`` is None when neither source knows — such a doc is skipped, because a
    NULL-run_id replay silently promotes single-sighting advisory claims to canonical.
    """
    row = (
        conn.execute(
            text(
                "SELECT run_id, count(*) FILTER (WHERE NOT invalid_pass) AS n_valid "
                "  FROM km.extraction_passes WHERE doc_id = :d "
                " GROUP BY run_id ORDER BY max(created_at) DESC, max(pass_no) DESC LIMIT 1"
            ),
            {"d": doc_id},
        )
        .mappings()
        .first()
    )
    staged = sorted(
        {
            r
            for r in conn.execute(
                text(
                    "SELECT DISTINCT group_meta->>'run_id' FROM km.chunk_extractions "
                    "WHERE doc_id = :d AND group_meta ? 'run_id'"
                ),
                {"d": doc_id},
            ).scalars()
            if r
        }
    )
    out: dict = {"run_id": None, "n_passes": None, "warning": None, "source": None}
    passes_run = str(row["run_id"]) if row else None
    if len(staged) > 1:
        out["warning"] = "multiple_staged_run_ids"
    chosen = passes_run
    out["source"] = "extraction_passes"
    if len(staged) == 1 and staged[0] != passes_run:
        out["warning"] = "run_id_mismatch"
        chosen = staged[0]
        out["source"] = "group_meta"
    if chosen is None and len(staged) == 1:
        chosen = staged[0]
        out["source"] = "group_meta"
        out["warning"] = out["warning"] or "no_extraction_passes_row"
    if chosen is None:
        return out
    out["run_id"] = uuid.UUID(chosen)
    n = int(row["n_valid"]) if row and str(row["run_id"]) == chosen else None
    if n is None:
        n = int(
            conn.execute(
                text(
                    "SELECT count(*) FILTER (WHERE NOT invalid_pass) FROM km.extraction_passes "
                    "WHERE doc_id = :d AND run_id = CAST(:r AS uuid)"
                ),
                {"d": doc_id, "r": chosen},
            ).scalar_one()
            or 0
        )
    out["n_passes"] = n or None
    return out


def affected_docs(conn, *, max_docs: int | None = None) -> list[dict]:
    """Every doc with >= 1 claim bound to a scrubbed entity, most-affected first.

    Derived live (review M2) from the union of the still-matching live criterion and the
    scrub's own audit rows, so it works before AND after ``--phase scrub --apply``.
    """
    entity_ids, _ = _scrub_scope(conn)
    if not entity_ids:
        return []
    rows = (
        conn.execute(
            text(
                """
                SELECT c.doc_id,
                       count(*)                              AS bound_claims,
                       count(DISTINCT c.entity_id)           AS bound_entities,
                       (SELECT count(*) FROM km.claims x WHERE x.doc_id = c.doc_id) AS doc_claims
                  FROM km.claims c
                 WHERE c.entity_id = ANY(CAST(:e AS uuid[]))
                 GROUP BY c.doc_id
                 ORDER BY count(*) DESC, c.doc_id
                """
            ),
            {"e": entity_ids},
        )
        .mappings()
        .all()
    )
    out = [dict(r) for r in rows]
    return out[:max_docs] if max_docs else out


def replay(conn, *, actor: str, apply: bool = False, max_docs: int | None = None, txn=None) -> dict:
    """Tear down + re-enqueue `resolve` for every affected doc, ONE transaction per doc.

    The resolve payload matches the extract stage's own shape EXACTLY
    (``{"run_id": str, "n_passes": int}``, extract.py:3065-3067 -> resolve.py:1391) plus a
    ``rerun`` nonce so ``km.jobs_dedupe_uniq`` cannot suppress the re-enqueue (M1).
    """
    txn = txn or _no_txn
    docs = affected_docs(conn, max_docs=max_docs)
    report: dict = {
        "phase": "replay",
        "applied": bool(apply),
        "docs": [],
        "skipped": [],
        "claims_torn_down": 0,
        "sightings_torn_down": 0,
        "warnings": [],
    }
    for d in docs:
        rec = recover_run_id(conn, d["doc_id"])
        entry = {
            "doc_id": str(d["doc_id"]),
            "bound_claims": int(d["bound_claims"]),
            "bound_entities": int(d["bound_entities"]),
            "doc_claims": int(d["doc_claims"]),
            "run_id": str(rec["run_id"]) if rec["run_id"] else None,
            "n_passes": rec["n_passes"],
            "run_id_source": rec["source"],
        }
        if rec["warning"]:
            entry["warning"] = rec["warning"]
            report["warnings"].append({"doc_id": entry["doc_id"], "warning": rec["warning"]})
        if rec["run_id"] is None:
            # C1: never replay without the saturation run_id.
            entry["reason"] = "no_recoverable_run_id"
            report["skipped"].append(entry)
            continue
        report["docs"].append(entry)
        if not apply:
            continue
        with txn():
            counts = teardown_claim_layer(conn, d["doc_id"], actor=actor)
            entry["teardown"] = counts
            report["claims_torn_down"] += counts["claims"]
            report["sightings_torn_down"] += counts["sightings"]
            nonce = _audit(
                conn,
                actor,
                "remediate.replay",
                {
                    "doc_id": entry["doc_id"],
                    "run_id": entry["run_id"],
                    "teardown": counts,
                },
            )
            payload = {"run_id": entry["run_id"], "rerun": nonce}
            if rec["n_passes"]:
                payload["n_passes"] = int(rec["n_passes"])
            entry["enqueued"] = enqueue(conn, "resolve", doc_id=d["doc_id"], payload=payload)
    return report


# ---------------------------------------------------------------------------
# phase 3 — census + verify
# ---------------------------------------------------------------------------
_MAGNET_SQL = text(
    """
    SELECT e.entity_id, e.canonical_name, count(DISTINCT c.entity_surface) AS surfaces,
           count(*) AS claims
      FROM km.entities e JOIN km.claims c USING (entity_id)
     GROUP BY 1, 2 HAVING count(DISTINCT c.entity_surface) >= :min_surfaces
     ORDER BY 3 DESC LIMIT 50
    """
)


def census(conn, *, magnet_min_surfaces: int = 5, sample: int = 200) -> dict:
    """The pre-replay snapshot every verify assertion is measured against. Read-only."""
    scrubbed, _ = _scrub_scope(conn)

    def one(q: str, p: dict | None = None):
        return conn.execute(text(q), p or {}).scalar_one()

    snap: dict = {
        "taken_at": datetime.now(UTC).isoformat(),
        "claims": int(one("SELECT count(*) FROM km.claims")),
        "entities": int(one("SELECT count(*) FROM km.entities")),
        "aliases": int(one("SELECT count(*) FROM km.entity_aliases")),
        "sightings": int(one("SELECT count(*) FROM km.claim_sightings")),
        "tensions": int(one("SELECT count(*) FROM km.tensions")),
        "needs_reeval": int(one("SELECT count(*) FROM km.tensions WHERE needs_reeval")),
        "review_items": int(one("SELECT count(*) FROM km.review_items")),
        "open_review_items": int(one("SELECT count(*) FROM km.review_items WHERE status = 'open'")),
        "orphaned_entities": int(
            one(
                "SELECT count(*) FROM km.entities e WHERE NOT EXISTS "
                "(SELECT 1 FROM km.claims c WHERE c.entity_id = e.entity_id)"
            )
        ),
        "magnets": [
            {
                "entity_id": str(r["entity_id"]),
                "canonical_name": r["canonical_name"],
                "surfaces": int(r["surfaces"]),
                "claims": int(r["claims"]),
            }
            for r in conn.execute(_MAGNET_SQL, {"min_surfaces": magnet_min_surfaces}).mappings()
        ],
        "scrubbed_entity_claims": {},
        "claim_id_sample": [],
        "residual_multi_owner_allowlisted": _residual_multi_owner(conn),
    }
    if scrubbed:
        snap["scrubbed_entity_claims"] = {
            str(r["entity_id"]): int(r["n"])
            for r in conn.execute(
                text(
                    "SELECT entity_id, count(*) AS n FROM km.claims "
                    "WHERE entity_id = ANY(CAST(:e AS uuid[])) GROUP BY 1"
                ),
                {"e": scrubbed},
            ).mappings()
        }
        snap["claim_id_sample"] = list(
            conn.execute(
                text(
                    "SELECT claim_id FROM km.claims WHERE doc_id IN ("
                    "  SELECT DISTINCT doc_id FROM km.claims "
                    "   WHERE entity_id = ANY(CAST(:e AS uuid[]))) "
                    "ORDER BY claim_id LIMIT :n"
                ),
                {"e": scrubbed, "n": sample},
            ).scalars()
        )
    return snap


def _residual_multi_owner(conn) -> int:
    """review m2: ALLOWLISTED tokens still owned by >= 2 non-merged entities — the residual the
    scrub deliberately does NOT touch (the Task-1 ambiguity guard + similarity divert carry
    them). Reported so the residual is visible, not silent."""
    return int(
        conn.execute(
            text(
                """
                SELECT count(*) FROM (
                    SELECT kv.k, v
                      FROM km.entities e
                      CROSS JOIN LATERAL jsonb_each(e.identifiers) kv(k, val)
                      CROSS JOIN LATERAL jsonb_array_elements_text(kv.val) t(v)
                     WHERE e.status <> 'merged' AND kv.k = ANY(:allow)
                       AND jsonb_typeof(kv.val) = 'array'
                     GROUP BY 1, 2 HAVING count(DISTINCT e.entity_id) >= 2
                ) x
                """
            ),
            {"allow": sorted(HARD_BINDING_KINDS)},
        ).scalar_one()
        or 0
    )


def verify(conn, *, baseline: dict | None = None, magnet_min_surfaces: int = 5) -> dict:
    """Post-replay report (plan phase 3 + review M4). Read-only."""
    now = census(conn, magnet_min_surfaces=magnet_min_surfaces)
    base = baseline or {}
    sample = base.get("claim_id_sample") or []
    missing = 0
    if sample:
        present = set(
            conn.execute(
                text("SELECT claim_id FROM km.claims WHERE claim_id = ANY(:s)"), {"s": sample}
            ).scalars()
        )
        missing = len([c for c in sample if c not in present])
    rebound = {}
    for eid, before in (base.get("scrubbed_entity_claims") or {}).items():
        after = int(
            conn.execute(
                text("SELECT count(*) FROM km.claims WHERE entity_id = CAST(:e AS uuid)"),
                {"e": eid},
            ).scalar_one()
        )
        if after != before:
            rebound[eid] = {"before": before, "after": after, "delta": after - before}
    return {
        "phase": "verify",
        "magnets": {
            "min_surfaces": magnet_min_surfaces,
            "count": len(now["magnets"]),
            "max_surfaces": max((m["surfaces"] for m in now["magnets"]), default=0),
            "top": now["magnets"][:10],
        },
        "orphaned_entities": {
            "before": base.get("orphaned_entities"),
            "after": now["orphaned_entities"],
            "note": "left for review/twin-sweep — never deleted here",
        },
        # M4: pole_claims has no FK, so tensions SURVIVE the window; contradict re-runs via
        # NextJob chaining and the (ttype, dedupe_key) upsert self-heals re-detected rows while
        # ghost tensions stay flagged for the owner. The count must NOT move.
        "tensions": {"before": base.get("tensions"), "after": now["tensions"]},
        "needs_reeval": {"before": base.get("needs_reeval"), "after": now["needs_reeval"]},
        "review_items": {
            "before": base.get("review_items"),
            "after": now["review_items"],
            "minted_by_replay": (now["review_items"] - base["review_items"])
            if base.get("review_items") is not None
            else None,
        },
        "sightings": {"before": base.get("sightings"), "after": now["sightings"]},
        "claim_id_stability": {"sampled": len(sample), "missing": missing},
        "residual_multi_owner_allowlisted": now["residual_multi_owner_allowlisted"],
        "rebound": {"entities_changed": len(rebound), "detail": rebound},
        "claims": {"before": base.get("claims"), "after": now["claims"]},
        "census": now,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--actor", required=True, help="attribution for every write (MANDATORY)")
    p.add_argument("--phase", choices=["scrub", "replay", "verify", "all"], default="all")
    p.add_argument("--apply", action="store_true", help="WRITE. Default is --dry-run.")
    p.add_argument("--dry-run", action="store_true", help="explicit no-op default")
    p.add_argument("--max-docs", type=int, default=None, help="cap the replay's doc count")
    p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="report/diff directory")
    p.add_argument("--baseline", type=Path, default=None, help="census JSON for --phase verify")
    p.add_argument(
        "--revert-scrub",
        action="store_true",
        help="undo BOTH scrub halves (identifiers + aliases) from their audit rows; "
        "add --apply to write. Does NOT restore the claim layer — a replayed doc is "
        "re-resolved by the pipeline.",
    )
    args = p.parse_args(argv)
    if args.apply and args.dry_run:
        raise SystemExit("--apply and --dry-run are mutually exclusive")
    args.dry_run = not args.apply
    return args


def _write(out_dir: Path, name: str, obj: dict) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    path.write_text(json.dumps(obj, indent=2, default=str, ensure_ascii=False), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from km.common.config import driver_dsn
    from km.common.db import get_engine

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    mode = "apply" if args.apply else "dry-run"
    print(f"=== remediate_hard_id — {mode.upper()} — actor={args.actor} phase={args.phase} ===")
    print(f"    allowlist (binding-eligible kinds) = {sorted(HARD_BINDING_KINDS)}")

    report: dict = {"mode": mode, "actor": args.actor, "phase": args.phase, "at": stamp}
    with engine.connect() as conn:
        # APPLY: commit-as-you-go — every ``with txn():`` block below is a REAL transaction, so
        # the scrub commits as one unit and the replay commits ONE TRANSACTION PER DOC (a long
        # 60-doc drain must not sit in a single hours-long transaction, and a doc that fails
        # must not roll back the docs already torn down + enqueued).
        # DRY RUN: one outer transaction that is ALWAYS rolled back. The phase functions do not
        # write when apply=False; this makes "writes NOTHING" structurally true as well.
        outer = None if args.apply else conn.begin()
        txn = (lambda: _commit_scope(conn)) if args.apply else _no_txn
        try:
            if args.revert_scrub:
                # Undo BOTH halves from their audit rows. The claim layer is NOT restored:
                # a replayed doc is re-resolved by the pipeline, not by this tool.
                n_ids = revert_identifier_scrub(conn, actor=args.actor, apply=args.apply, txn=txn)
                n_alias = revert_alias_scrub(conn, actor=args.actor, apply=args.apply, txn=txn)
                report["revert_identifier_scrub"] = n_ids
                report["revert_alias_scrub"] = n_alias
                print(f"revert: {n_ids} entities' identifiers, {n_alias} alias rows")
            elif args.phase == "verify":
                base = json.loads(args.baseline.read_text()) if args.baseline else None
                if base is None:
                    latest = sorted(args.out_dir.glob("remediate-baseline-*.json"))
                    base = json.loads(latest[-1].read_text()) if latest else None
                report["verify"] = verify(conn, baseline=base)
                print(json.dumps(report["verify"], indent=2, default=str)[:4000])
            else:
                if args.phase in ("scrub", "all"):
                    ids_rep = scrub_identifiers(conn, actor=args.actor, apply=args.apply, txn=txn)
                    alias_rep = scrub_aliases(conn, actor=args.actor, apply=args.apply, txn=txn)
                    report["scrub_identifiers"] = ids_rep
                    report["scrub_aliases"] = alias_rep
                    print(
                        f"scrub: identifiers on {ids_rep['entities']} entities "
                        f"({ids_rep['tokens']} tokens, kinds={ids_rep['kinds']}); "
                        f"aliases deleted {alias_rep['deleted']} "
                        f"(vetoed {alias_rep['vetoed']}, "
                        f"by_group {alias_rep['by_group']}, "
                        f"token-only {alias_rep['by_token_only']})"
                    )
                if args.phase in ("replay", "all"):
                    # The baseline census is taken BEFORE any replay write — it is what the
                    # verify phase measures against (M4).
                    base = census(conn)
                    report["baseline"] = base
                    path = _write(args.out_dir, f"remediate-baseline-{stamp}.json", base)
                    print(f"baseline census -> {path}")
                    rep = replay(
                        conn,
                        actor=args.actor,
                        apply=args.apply,
                        max_docs=args.max_docs,
                        txn=txn,
                    )
                    report["replay"] = rep
                    print(
                        f"replay: {len(rep['docs'])} docs "
                        f"({sum(d['doc_claims'] for d in rep['docs'])} claims in scope), "
                        f"{len(rep['skipped'])} skipped, {len(rep['warnings'])} warnings"
                    )
            if outer is not None:
                outer.rollback()
        except Exception:
            if outer is not None:
                outer.rollback()
            raise

    path = _write(args.out_dir, f"remediate-hard-id-{args.phase}-{mode}-{stamp}.json", report)
    print(f"report -> {path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
