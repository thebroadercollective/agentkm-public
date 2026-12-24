"""Predict the ``needs_reeval`` tension churn of the session-27 §4 re-extraction campaign.

Design ``docs/plans/session-27/2026-08-05-scope-polarity-joint-design.md`` §4 makes the
prediction a HARD GATE — "the campaign flags intersecting tensions ``needs_reeval``, churning
the existing 89-item human queue — the owner is told BEFORE the campaign runs, with the
predicted count" — but specifies no method (session-29 task list A6 / gap 10). This is the
method.

**The mechanism being predicted.** Both teardown paths flag tensions with exactly one
statement, keyed on the claim ids the teardown DELETEs:

    ``UPDATE km.tensions SET needs_reeval = true WHERE pole_claims && :d``

* ``src/km/claims/reextract.py:321`` — chunk-scoped span replace (``reextract``)
* ``src/km/claims/reextract.py:553`` — doc-scoped ``_teardown_doc``, i.e. BOTH
  ``teardown_doc_claims`` and ``teardown_claim_layer`` (the §4 campaign's tool, tier i and ii)

``:d`` is the doc's full deleted-claim set (``_teardown_doc`` DELETEs ``km.claims WHERE
doc_id = :d`` RETURNING claim_id), and tensions are NEVER deleted (contract row 14). So the
prediction is a pure set intersection, computable read-only before the fact:

    predicted = | { t in km.tensions : t.pole_claims INTERSECT claims(tier_i ∪ tier_ii) != {} } |

**Tier resolution** (design §4):

* tier (i) re-EXTRACT = docs contributing poles to the 133 hard pairs
  (``eval/reports/session-27/tcf-pairs.jsonl``, rows with ``would_mint`` and
  ``ttype == 'hard'``, both ``doc_a_id`` and ``doc_b_id``) ∪ the A/B stratum
  (``eval/reports/session-28/ab/runs/a0-r1/campaign-manifest.json``, all slices H/W/C).
  Both are FILE-resolved, so ``--dry-run`` reports this tier exactly.
* tier (ii) re-RESOLVE replay = "all remaining docs carrying double-encoded ``negates``
  claims" (§3 C2 corpus-wide vintage effect, review F7). **Criterion implemented:** a claim is
  double-encoded iff ``polarity == 'negates' AND has_neg_token(value_raw)`` — the exact
  ``negates`` + token-carrying cell of the §3 C2 four-cell truth table, i.e. precisely the
  claims whose identity keys MOVE when ``[resolution].polarity_fold_enabled`` flips
  (``eff_polarity`` folds them to ``'affirms'``). The predicate is taken from the SHIPPED
  constant — :func:`km.claims.scope_vote.has_neg_token` — never re-implemented in SQL, so it
  cannot drift from the resolver (design F10). Tier (ii) is reported EXCLUSIVE of tier (i).
  The measured 5,907 vs the census's 5,908 differ by EXACTLY ONE claim ("No. I didn't take
  any position about it.") excluded by the shipped predicate's G8a ``no(?!\\.)`` edge — the
  delta is a confirmation the shipped predicate is in use, not an approximation error.

**Limits / approximations (state these to the owner with the number):**

1. The criterion is evaluated on the CURRENT (pre-flip, fold-off) claim vintage. It is
   independent of the flag's state — ``polarity``/``value_raw`` are stored columns, not
   fold outputs — so it is well-defined with the fold off, which is the whole point.
2. It predicts flags caused by the TEARDOWN only. Post-campaign re-resolve/contradict may
   MINT new tensions and self-heal re-detected ones via the ``(ttype, dedupe_key)`` upsert
   (which sets ``needs_reeval = false``, ``contradict.py:482``). This tool is an upper bound
   on the teardown's flagging and says nothing about the net post-campaign queue.
3. ``pole_claims`` has no FK, so it can carry ghost ids from earlier teardowns. Those are
   counted and reported separately; they can never be re-flagged by this campaign.
4. Tensions ALREADY ``needs_reeval`` are counted in the total but also broken out, since the
   owner-facing "churn" is the NEWLY flagged subset (the 89-item queue's growth).

**OI-201 safety.** Strictly read-only (``postgresql_readonly=True`` + an explicit transaction
rolled back in ``finally``). No ``embedding``/``embedding_v``/``tsv`` column is ever named, no
aggregate runs over a vector column, every scan is bounded (``km.tensions`` is 2,188 rows; the
non-affirms claim slice is ~8.7k rows; the doc-set claim fetch is narrow-projection). All
intersection work happens in Python. ``statement_timeout`` is pinned via
``SELECT set_config(..., true)`` (psycopg3 rejects bound params in utility statements) and
``work_mem`` via a literal ``SET LOCAL``.

Usage::

    python eval/tools/session29_predict_reeval_churn.py --dry-run
    python eval/tools/session29_predict_reeval_churn.py --out /tmp/churn.json
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import text  # noqa: E402

from km.claims.scope_vote import has_neg_token  # noqa: E402

DEFAULT_PAIRS = "eval/reports/session-27/tcf-pairs.jsonl"
DEFAULT_MANIFEST = "eval/reports/session-28/ab/runs/a0-r1/campaign-manifest.json"

#: Non-affirms claims only (~8.7k of 282k). ``value_raw`` is filtered in Python by the shipped
#: ``has_neg_token``. No vector/tsv column is named.
_NEG_CLAIMS_SQL = """
    SELECT c.claim_id, c.doc_id, c.polarity, c.value_raw
    FROM km.claims c
    WHERE c.polarity <> 'affirms'
"""

#: Narrow projection over the campaign doc set (two columns, no text bodies).
_DOCSET_CLAIMS_SQL = """
    SELECT c.claim_id, c.doc_id
    FROM km.claims c
    WHERE c.doc_id = ANY(CAST(:docs AS uuid[]))
"""

#: 2,188 rows; ``pole_claims`` is text[] of claim ids. ``engine_rationale`` deliberately unread.
_TENSIONS_SQL = """
    SELECT t.tension_id, t.ttype::text AS ttype, t.status::text AS status,
           t.dismissed_spurious, t.needs_reeval, t.pole_claims
    FROM km.tensions t
"""


def _load_json_rows(path: Path) -> list[dict]:
    """tcf-pairs is a pretty-printed JSON ARRAY despite the ``.jsonl`` name — accept both."""
    raw = path.read_text(encoding="utf-8")
    stripped = raw.lstrip()
    if stripped.startswith("["):
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError(f"{path}: expected a JSON array of pair rows")
        return [dict(r) for r in rows]
    return [json.loads(ln) for ln in raw.splitlines() if ln.strip()]


def hard_pair_docs(pairs_path: Path) -> tuple[set[str], int]:
    """Docs contributing poles to the minted HARD pairs (design §4's "133 hard pairs")."""
    docs: set[str] = set()
    n_hard = 0
    for r in _load_json_rows(pairs_path):
        # `would_mint` is belt-and-braces: on the session-27 file every ttype=='hard' row
        # has would_mint=True, so it currently filters nothing. It is NOT the scorer's
        # slice-H filter (`hard OR ttype-absent`) — absent-ttype rows are the 2,649
        # non-minting pairs and must stay OUT of the tier-(i) doc set.
        if not r.get("would_mint") or r.get("ttype") != "hard":
            continue
        n_hard += 1
        for key in ("doc_a_id", "doc_b_id"):
            v = r.get(key)
            if v:
                docs.add(str(v))
    return docs, n_hard


def stratum_docs(manifest_path: Path) -> set[str]:
    """The A/B stratum (all slices H/W/C) from the campaign manifest."""
    from scope_ab_score import load_campaign_manifest

    manifest = load_campaign_manifest(manifest_path)
    return {d for docs in manifest["slice_docs"].values() for d in docs}


def _read_only_conn():
    from km.common.config import driver_dsn
    from km.common.db import get_engine

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    return get_engine().connect().execution_options(postgresql_readonly=True)


def fetch_db_state(tier_i_docs: list[str], *, statement_timeout: str = "120s") -> dict[str, Any]:
    """One read-only, rolled-back transaction: neg claims, tier-i claims, all tensions."""
    with _read_only_conn() as conn:
        trans = conn.begin()
        try:
            # set_config == SET LOCAL but parameterizable — psycopg3's server-side binding
            # rejects parameters in utility statements (same rule as retrieval/hybrid.py).
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"),
                {"t": statement_timeout},
            )
            conn.execute(text("SET LOCAL work_mem = '16MB'"))
            neg = conn.execute(text(_NEG_CLAIMS_SQL)).mappings().all()
            tier_i_claims = (
                conn.execute(text(_DOCSET_CLAIMS_SQL), {"docs": tier_i_docs}).mappings().all()
                if tier_i_docs
                else []
            )
            tensions = conn.execute(text(_TENSIONS_SQL)).mappings().all()
        finally:
            trans.rollback()
    return {
        "neg_claims": [dict(r) for r in neg],
        "tier_i_claims": [dict(r) for r in tier_i_claims],
        "tensions": [dict(r) for r in tensions],
    }


def predict(
    *,
    tier_i_docs: set[str],
    hard_docs: set[str],
    stratum: set[str],
    n_hard_pairs: int,
    db: dict[str, Any],
    statement_timeout: str,
) -> dict[str, Any]:
    """Pure function over the fetched state — the whole prediction, no DB access."""
    # --- tier (ii): docs carrying double-encoded negates claims, EXCLUSIVE of tier (i).
    double_encoded: list[dict] = [
        r for r in db["neg_claims"] if r["polarity"] == "negates" and has_neg_token(r["value_raw"])
    ]
    de_docs = {str(r["doc_id"]) for r in double_encoded}
    tier_ii_docs = de_docs - tier_i_docs

    # --- claim id sets per tier. tier (i) claims come from the doc-set fetch; tier (ii)'s
    # teardown also deletes EVERY claim of those docs, not just the double-encoded ones, so
    # the tier-(ii) claim set must be the docs' full claim sets. They are fetched in the same
    # narrow projection below by the caller (second pass) — see main().
    tier_i_claims = {
        str(r["claim_id"]) for r in db["tier_i_claims"] if str(r["doc_id"]) in tier_i_docs
    }
    tier_ii_claims = {str(r["claim_id"]) for r in db.get("tier_ii_claims", [])}

    all_claim_ids = {str(r["claim_id"]) for r in db.get("all_claim_ids", [])}

    # --- intersect tensions.
    by_bucket: collections.Counter[str] = collections.Counter()
    ttype_new: collections.Counter[str] = collections.Counter()
    status_new: collections.Counter[str] = collections.Counter()
    total_flagged = 0
    newly_flagged = 0
    already_flagged_touched = 0
    ghost_only = 0
    current_needs_reeval = 0
    current_open_needs_reeval = 0
    n_tensions = 0

    for t in db["tensions"]:
        n_tensions += 1
        if t["needs_reeval"]:
            current_needs_reeval += 1
            if t["status"] == "open" and not t["dismissed_spurious"]:
                current_open_needs_reeval += 1
        poles = {str(p) for p in (t["pole_claims"] or [])}
        hits_i = bool(poles & tier_i_claims)
        hits_ii = bool(poles & tier_ii_claims)
        if all_claim_ids and not (poles & all_claim_ids):
            ghost_only += 1
        if not (hits_i or hits_ii):
            continue
        total_flagged += 1
        bucket = "both" if (hits_i and hits_ii) else ("tier_i_only" if hits_i else "tier_ii_only")
        by_bucket[bucket] += 1
        if t["needs_reeval"]:
            already_flagged_touched += 1
        else:
            newly_flagged += 1
            ttype_new[str(t["ttype"])] += 1
            if t["status"] == "open" and not t["dismissed_spurious"]:
                status_new["open"] += 1
            elif t["dismissed_spurious"]:
                # compliant-dismissal rows keep status='open'; keep them OUT of the
                # open bucket or queue_after_worst_case silently inflates.
                status_new[f"{t['status']}_dismissed"] += 1
            else:
                status_new[str(t["status"])] += 1

    return {
        "generated_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "statement_timeout": statement_timeout,
        "criterion": {
            "tier_i": "hard-pair pole docs (tcf-pairs would_mint & ttype=hard) UNION A/B stratum",
            "tier_ii": "docs with polarity='negates' AND has_neg_token(value_raw), minus tier i",
            "flag_mechanism": "UPDATE km.tensions SET needs_reeval=true WHERE pole_claims && :d"
            " (reextract.py:321 chunk-scoped / reextract.py:553 doc-scoped teardown)",
        },
        "doc_sets": {
            "hard_pairs": n_hard_pairs,
            "hard_pair_docs": len(hard_docs),
            "ab_stratum_docs": len(stratum),
            "tier_i_docs": len(tier_i_docs),
            "double_encoded_claims": len(double_encoded),
            "double_encoded_docs": len(de_docs),
            "tier_ii_docs_exclusive": len(tier_ii_docs),
            "campaign_docs_total": len(tier_i_docs | tier_ii_docs),
        },
        "claim_sets": {
            "tier_i_claims": len(tier_i_claims),
            "tier_ii_claims": len(tier_ii_claims),
            "campaign_claims_total": len(tier_i_claims | tier_ii_claims),
            "corpus_claims": len(all_claim_ids) or None,
        },
        "current": {
            "tensions_total": n_tensions,
            "needs_reeval_any_status": current_needs_reeval,
            "needs_reeval_open_not_dismissed": current_open_needs_reeval,
            "ghost_only_tensions": ghost_only if all_claim_ids else None,
        },
        "predicted": {
            "tensions_touched_total": total_flagged,
            "newly_flagged": newly_flagged,
            "already_needs_reeval_touched": already_flagged_touched,
            "by_tier": dict(by_bucket),
            "newly_flagged_by_ttype": dict(ttype_new),
            "newly_flagged_by_status": dict(status_new),
            "queue_after_worst_case": current_open_needs_reeval + status_new.get("open", 0),
        },
        "caveats": [
            "UPPER BOUND on teardown-caused flagging, BEFORE self-heal: re-detected tensions"
            " whose (ttype, dedupe_key) is unchanged upsert needs_reeval back to false"
            " (contradict.py). Fold-moved dedupe_keys (the double-encoded class) do NOT"
            " self-heal — staying flagged is the design intent for exactly those.",
            "EXCLUDES new minting: post-campaign contradict on new-vintage claims can mint"
            " NEW tensions, so the true net queue can move in either direction.",
            "SNAPSHOT-SCOPED: computed against the corpus totals in 'current'/'claim_sets'."
            " Any ingestion or claim-layer change invalidates it — re-run immediately before"
            " the campaign window and hand the owner THAT number.",
        ],
        "tier_ii_doc_ids": sorted(tier_ii_docs),
    }


def _fetch_claim_ids(doc_ids: list[str], *, statement_timeout: str) -> list[dict]:
    if not doc_ids:
        return []
    with _read_only_conn() as conn:
        trans = conn.begin()
        try:
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"),
                {"t": statement_timeout},
            )
            conn.execute(text("SET LOCAL work_mem = '16MB'"))
            rows = conn.execute(text(_DOCSET_CLAIMS_SQL), {"docs": doc_ids}).mappings().all()
        finally:
            trans.rollback()
    return [dict(r) for r in rows]


def _fetch_all_claim_ids(*, statement_timeout: str) -> list[dict]:
    """Corpus claim-id list — used ONLY to classify ghost poles. Single narrow column."""
    with _read_only_conn() as conn:
        trans = conn.begin()
        try:
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"),
                {"t": statement_timeout},
            )
            conn.execute(text("SET LOCAL work_mem = '16MB'"))
            rows = conn.execute(text("SELECT c.claim_id FROM km.claims c")).mappings().all()
        finally:
            trans.rollback()
    return [dict(r) for r in rows]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pairs", default=DEFAULT_PAIRS, help="tcf-pairs census (hard-pair docs)")
    ap.add_argument("--campaign-manifest", default=DEFAULT_MANIFEST, help="A/B stratum docs")
    ap.add_argument("--out", help="write the prediction JSON here")
    ap.add_argument("--statement-timeout", default="120s")
    ap.add_argument(
        "--no-ghost-census",
        action="store_true",
        help="skip the corpus claim-id fetch used to classify ghost poles",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="resolve the FILE-derived doc sets (tier i) only; touch no DB",
    )
    args = ap.parse_args(argv)

    hard_docs, n_hard_pairs = hard_pair_docs(_REPO_ROOT / args.pairs)
    stratum = stratum_docs(_REPO_ROOT / args.campaign_manifest)
    tier_i_docs = hard_docs | stratum

    print(
        f"tier (i): {n_hard_pairs} hard pairs -> {len(hard_docs)} pole docs; "
        f"A/B stratum {len(stratum)} docs; union {len(tier_i_docs)} docs",
        file=sys.stderr,
    )
    if args.dry_run:
        print(
            "tier (ii) is DB-derived (double-encoded negates claims) — not resolvable dry",
            file=sys.stderr,
        )
        out = {
            "dry_run": True,
            "doc_sets": {
                "hard_pairs": n_hard_pairs,
                "hard_pair_docs": len(hard_docs),
                "ab_stratum_docs": len(stratum),
                "tier_i_docs": len(tier_i_docs),
            },
            "tier_i_doc_ids": sorted(tier_i_docs),
        }
        print(json.dumps(out, indent=2))
        return 0

    tier_i_list = sorted(tier_i_docs)
    db = fetch_db_state(tier_i_list, statement_timeout=args.statement_timeout)

    # tier (ii) doc set is only known after the neg-claim fetch; its teardown deletes those
    # docs' FULL claim sets, so a second narrow fetch is required.
    double_encoded_docs = {
        str(r["doc_id"])
        for r in db["neg_claims"]
        if r["polarity"] == "negates" and has_neg_token(r["value_raw"])
    }
    tier_ii_list = sorted(double_encoded_docs - tier_i_docs)
    db["tier_ii_claims"] = _fetch_claim_ids(tier_ii_list, statement_timeout=args.statement_timeout)
    if not args.no_ghost_census:
        db["all_claim_ids"] = _fetch_all_claim_ids(statement_timeout=args.statement_timeout)

    result = predict(
        tier_i_docs=tier_i_docs,
        hard_docs=hard_docs,
        stratum=stratum,
        n_hard_pairs=n_hard_pairs,
        db=db,
        statement_timeout=args.statement_timeout,
    )

    d, c, cur, p = (
        result["doc_sets"],
        result["claim_sets"],
        result["current"],
        result["predicted"],
    )
    print(
        "\n".join(
            [
                "",
                "=== session-27 §4 campaign — predicted needs_reeval churn ===",
                f"tier (i)  re-EXTRACT : {d['tier_i_docs']:>4} docs "
                f"({d['hard_pair_docs']} hard-pair poles + {d['ab_stratum_docs']} A/B stratum)"
                f" -> {c['tier_i_claims']:,} claims",
                f"tier (ii) re-RESOLVE : {d['tier_ii_docs_exclusive']:>4} docs "
                f"({d['double_encoded_claims']:,} double-encoded negates claims over "
                f"{d['double_encoded_docs']} docs, tier-i overlap removed)"
                f" -> {c['tier_ii_claims']:,} claims",
                f"campaign total       : {d['campaign_docs_total']:>4} docs / "
                f"{c['campaign_claims_total']:,} claims torn down",
                "",
                f"tensions in km                    : {cur['tensions_total']:,}",
                f"currently needs_reeval (any)      : {cur['needs_reeval_any_status']}",
                f"currently needs_reeval + open     : {cur['needs_reeval_open_not_dismissed']}"
                "   <- the '89-item queue'",
                f"ghost-pole-only tensions          : {cur['ghost_only_tensions']}",
                "",
                f"PREDICTED tensions touched        : {p['tensions_touched_total']}"
                "   [upper bound: teardown flagging, BEFORE self-heal]",
                f"  of which NEWLY flagged          : {p['newly_flagged']}",
                f"  already needs_reeval            : {p['already_needs_reeval_touched']}",
                f"  by tier                         : {p['by_tier']}",
                f"  new, by ttype                   : {p['newly_flagged_by_ttype']}",
                f"  new, by status                  : {p['newly_flagged_by_status']}",
                f"WORST-CASE open queue after       : {p['queue_after_worst_case']}"
                f" (was {cur['needs_reeval_open_not_dismissed']}; unchanged-key tensions"
                " self-heal on re-detection; new minting NOT included)",
                "",
                "SNAPSHOT-SCOPED — re-run immediately before the campaign window;"
                " the owner memo must carry the caveats block verbatim.",
                "",
            ]
        ),
        file=sys.stderr,
    )

    payload = json.dumps(result, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(payload + "\n", encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(payload)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
