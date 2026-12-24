#!/usr/bin/env python3
"""Export the slice-H POLE claim payloads that ``scope_ab_score.py --baseline-claims`` needs.

Authority: ``docs/plans/session-28/2026-08-06-scope-polarity-factorial-ab-plan.md`` §2 D3 +
``docs/progress/wave-7-session-28-handoff.md`` "Step 2 — assemble scorer inputs".

    session28_export_baseline_claims.py \
        --pairs eval/reports/session-27/tcf-pairs.jsonl \
        --campaign-manifest eval/reports/session-28/ab/runs/a0-r1/campaign-manifest.json \
        --out eval/reports/session-28/ab/score/baseline-claims.json

WHAT THE SCORER ACTUALLY WANTS (derived from the code, not from prose):

* ``--baseline-claims`` is loaded with the plain ``_load_json`` (``scope_ab_score.py:1446``),
  so the file is ONE JSON OBJECT — **not** JSONL — keyed by ``claim_id`` string:
  ``{claim_id: {claim payload}}``. ``_clearance_for_run`` looks the poles up as
  ``baseline_claims.get(str(pair["claim_a_id"]))`` (``scope_ab_score.py:429-430``); a miss is
  counted ``not_evaluable``, never an error — which is exactly why a silently-short export
  would deflate G-S1 without failing anything.
* The payload is consumed ONLY by ``_match_pole`` → ``tension_counterfactual.match_keys``
  (``scope_ab_score.py:404-409``), i.e. by ``scope_blind_key`` over each attribute-token
  variant. The pole's OWN scope is never read: clearance compares the two matched ARM
  winners' post-vote scopes (``scope_ab_score.py:440-444``). So the load-bearing fields are
  exactly: ``entity_surface`` (fallback ``entity_id``), ``attribute_surface`` /
  ``attribute_canonical_name`` (fallback ``attribute_id``; ``attribute_hint`` does not exist
  on ``km.claims`` — that is the cross-plane gap ``match_keys`` bridges), ``value_type``,
  ``value_raw``, ``modality``, ``polarity``. Everything else this script emits is diagnostic.

WHICH claim_ids: the pairs are filtered EXACTLY as the scorer filters them — the
``ttype == 'hard' or absent`` CLI filter (``scope_ab_score.py:1434-1438``) then
``_in_stratum_pairs`` against the campaign manifest's slice-H doc set (``:382``). Both are
imported from the scorer rather than re-implemented, so the two can never drift.

POSTURE: strictly READ-ONLY (``postgresql_readonly=True`` + an explicit read-only
transaction), OI-201-safe — a single primary-key ``claim_id = ANY(...)`` lookup, no scan, no
vector column touched, ``statement_timeout``/``work_mem`` pinned for the transaction.

⚠ SCORER COUPLING: the campaign manifest carries NO ``slice_h_pairs`` — the scorer MUST be
invoked with ``--slice-h-pairs eval/reports/session-27/tcf-pairs.jsonl`` (the same file this
export was built from), or it falls back to an empty pair list and G-S1 reads 0/65 loudly.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# The scorer's OWN filters — imported, never re-implemented (drift here is a scoring bug).
from scope_ab_score import _in_stratum_pairs, load_campaign_manifest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from km.common.db import get_engine  # noqa: E402

DEFAULT_PAIRS = "eval/reports/session-27/tcf-pairs.jsonl"
DEFAULT_MANIFEST = "eval/reports/session-28/ab/runs/a0-r1/campaign-manifest.json"

#: PK lookup only. The ``attributes`` join is deliberately LEFT and status-blind: unlike
#: ``tension_counterfactual.load_claims`` (which reproduces the production contradict gate),
#: this export must never DROP a pole — a dropped pole reads as ``not_evaluable`` and
#: deflates clearance. ``canonical_name`` is a matching bonus, not a filter.
_BASELINE_CLAIMS_SQL = """
    SELECT c.claim_id,
           c.doc_id,
           c.chunk_id,
           c.entity_id,
           c.entity_surface,
           c.attribute_id,
           c.attribute_surface,
           c.value_type,
           c.value_raw,
           c.value_norm,
           c.modality::text AS modality,
           c.polarity,
           c.scope,
           c.language,
           c.advisory,
           c.superseded_by,
           a.canonical_name AS attribute_canonical_name
    FROM km.claims c
    LEFT JOIN km.attributes a ON a.attribute_id = c.attribute_id
    WHERE c.claim_id = ANY(CAST(:ids AS text[]))
"""


def load_pairs(path: str | Path) -> list[dict]:
    """Load a tcf-pairs file the way ``scope_ab_score.main`` loads ``--slice-h-pairs``.

    Byte-for-byte the same rule (``scope_ab_score.py:1434-1438``): a leading ``[`` means one
    pretty-printed JSON array (which is what ``tcf-pairs.jsonl`` actually is, despite the
    extension), otherwise JSONL; then keep only ``ttype == 'hard'`` or rows with no ``ttype``.
    """
    raw = Path(path).read_text(encoding="utf-8")
    stripped = raw.lstrip()
    if stripped.startswith("["):
        pairs = json.loads(stripped)
    else:
        pairs = [json.loads(ln) for ln in raw.splitlines() if ln.strip()]
    return [p for p in pairs if p.get("ttype") == "hard" or "ttype" not in p]


def pole_claim_ids(pairs: list[dict], slice_h_docs: list[str]) -> tuple[list[str], list[dict]]:
    """In-stratum pairs (scorer's own filter) and the sorted distinct pole claim_ids."""
    kept = _in_stratum_pairs(pairs, slice_h_docs)[0]
    ids: set[str] = set()
    for p in kept:
        for key in ("claim_a_id", "claim_b_id"):
            if p.get(key) is not None:
                ids.add(str(p[key]))
    return sorted(ids), kept


def fetch_claims(claim_ids: list[str], *, statement_timeout: str = "30s") -> dict[str, dict]:
    """READ-ONLY primary-key fetch of the pole payloads, keyed by ``claim_id``."""
    if not claim_ids:
        return {}
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    out: dict[str, dict] = {}
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        trans = conn.begin()
        try:
            # OI-201: bounded and read-only by construction, and said so explicitly.
            # set_config == SET LOCAL but parameterizable — psycopg3's server-side binding
            # rejects parameters in utility statements (same rule as retrieval/hybrid.py).
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"),
                {"t": statement_timeout},
            )
            conn.execute(text("SET LOCAL work_mem = '16MB'"))
            rows = conn.execute(text(_BASELINE_CLAIMS_SQL), {"ids": claim_ids}).mappings().all()
        finally:
            trans.rollback()
    for r in rows:
        d: dict[str, Any] = dict(r)
        out[str(d["claim_id"])] = d
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__ and __doc__.splitlines()[0])
    ap.add_argument("--pairs", default=DEFAULT_PAIRS, help="tcf-pairs file (JSON array or JSONL)")
    ap.add_argument("--campaign-manifest", default=DEFAULT_MANIFEST)
    ap.add_argument("--out", required=True, help="output JSON {claim_id: payload}")
    ap.add_argument("--statement-timeout", default="30s")
    ap.add_argument(
        "--allow-missing",
        action="store_true",
        help=(
            "tolerate poles absent from km.claims (exit 0 with a loud warning). Default is "
            "FAIL: a missing pole silently deflates G-S1 as not_evaluable, and on the "
            "current substrate the expected missing count is 0 — nonzero means claim-id "
            "drift and must halt the scoring pipeline."
        ),
    )
    ap.add_argument("--dry-run", action="store_true", help="resolve the id set, touch no DB")
    args = ap.parse_args(argv)

    manifest = load_campaign_manifest(args.campaign_manifest)
    slice_h_docs = manifest["slice_docs"]["H"]
    pairs = load_pairs(args.pairs)
    ids, kept = pole_claim_ids(pairs, slice_h_docs)
    print(
        f"pairs: {len(pairs)} hard/untyped -> {len(kept)} in-stratum "
        f"({len(slice_h_docs)} slice-H docs); distinct poles: {len(ids)}",
        file=sys.stderr,
    )
    if args.dry_run:
        return 0

    claims = fetch_claims(ids, statement_timeout=args.statement_timeout)
    missing = [i for i in ids if i not in claims]
    if missing:
        print(
            f"{'WARNING' if args.allow_missing else 'ERROR'}: {len(missing)} of {len(ids)} "
            f"pole claim_ids are absent from km.claims — G-S1 would count their pairs "
            f"not_evaluable. First 5: {missing[:5]}",
            file=sys.stderr,
        )
        if not args.allow_missing:
            print("refusing to write a deflating export (use --allow-missing)", file=sys.stderr)
            return 1
    superseded = [k for k, v in claims.items() if v.get("superseded_by")]
    if superseded:
        print(f"NOTE: {len(superseded)} exported poles carry superseded_by", file=sys.stderr)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(claims, indent=1, default=str, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(claims)} claim payloads -> {out_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
