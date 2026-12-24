"""Compare-layer re-measure on the post-``si_recompute`` substrate — OI-140 / OI-142 / OI-124.

**Why this tool exists.** OI-140's recorded numbers (561 agreements / 23 new tensions) were
taken BEFORE OI-157's compare-time ``si_recompute`` landed, on a store whose RU ``si`` values
were wrong 25.6% of the time. The row's operative instruction is *re-measure, do not resume*.
This tool is that re-measurement, and it also carries the un-taken OI-124 re-measure (the only
part of that row still open) and the OI-142 delta.

**Read-only by construction**, on an LXC where read-only is not a safety property (OI-201):
the connection sets ``default_transaction_read_only = on`` plus SQLAlchemy's
``postgresql_readonly``, a ``statement_timeout``, and a conservative ``work_mem``. Every query
is PK/`= ANY(...)`-shaped over ``km.tensions`` (order 10^3 rows) and its pole claims; nothing
aggregates a ``vector(1024)`` column, and nothing scans ``km.claims`` unbounded.

**The four arms.** For every tension with exactly two resolvable poles it re-derives the
structured verdict under:

* ``base``      — the deployed engine (both levers off);
* ``scope``     — ``[contradiction] scope_key_normalization_enabled = true`` (OI-142);
* ``veto``      — ``[contradiction] recurring_event_veto_enabled = true`` (OI-140's guard);
* ``both``.

It re-evaluates the pair rather than reading the minted row, so — exactly as in the session-16
census — the arm counts differ slightly from the DB's ``ttype`` histogram (the DB records what
was minted at ingest vintage, under an older code version). The BASE arm is printed alongside
the DB histogram so that gap is visible rather than assumed away.

**The OI-124 census** is a separate section: pole pairs whose stored ``si`` values are equal
(within the attribute tolerance) but whose unit LABELS differ — the class that minted the
crawl's ``b1cdf5d4``. On the post-OI-157 code the expected count of *manufactured conflicts*
in that class is ZERO; the section prints the survivors so a non-zero result is loud.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/oi140_compare_remeasure.py [--json OUT.json] [--examples N]
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from sqlalchemy import text  # noqa: E402

from km.claims.compare import (  # noqa: E402
    _DEFAULT_QUANTITY_TOLERANCE,
    _canonical_unit,
    normalize_scope_keys,
    recurring_event_veto,
    scope_compatibility,
    values_conflict,
)
from km.claims.modality_matrix import classify_pair  # noqa: E402
from km.common.db import get_engine  # noqa: E402

_TENSIONS_SQL = text(
    """
    SELECT tension_id::text AS tension_id, ttype::text AS ttype, status::text AS status,
           dismissed_spurious, impact, pole_claims
    FROM km.tensions
    ORDER BY impact DESC
    """
)

_CLAIMS_SQL = text(
    """
    SELECT c.claim_id, c.value_type, c.value_norm, c.value_raw, c.scope, c.language,
           c.modality::text AS modality, c.polarity::text AS polarity,
           c.attribute_surface, c.entity_surface, c.doc_id::text AS doc_id,
           c.quote,
           a.tolerance AS tolerance
    FROM km.claims c
    JOIN km.attributes a ON a.attribute_id = c.attribute_id
    WHERE c.claim_id = ANY(:ids)
    """
)

ARMS = ("base", "scope", "veto", "both")


def _verdict(a: dict, b: dict, *, normalize: bool, veto: bool, cfg: dict) -> str | None:
    """The structured-tension verdict for one pole pair — a faithful re-implementation of
    ``km.claims.contradict._structured_ttype``'s decision path, minus the bounds envelope
    (which needs the attribute's principle rows; it is orthogonal to all three items and its
    absence is disclosed rather than silently folded in)."""
    if scope_compatibility(a["scope"], b["scope"], normalize_keys=normalize) != "comparable":
        return classify_pair(a["modality"], b["modality"], scope_compatible=False)
    vc = values_conflict(
        a["value_type"], a["value_norm"], b["value_norm"], a["tolerance"] or {}, cfg
    )
    if vc is None:
        return None
    if bool(vc) == (a["polarity"] != b["polarity"]):
        return None
    if veto and recurring_event_veto(
        a["scope"], a["quote"], a["value_raw"], b["scope"], b["quote"], b["value_raw"]
    ):
        return None
    return classify_pair(a["modality"], b["modality"], scope_compatible=True)


def _si(norm) -> float | None:
    if not isinstance(norm, dict):
        return None
    v = norm.get("si")
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    return float(v)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", type=Path, help="write the full per-tension record here")
    ap.add_argument("--examples", type=int, default=8, help="examples printed per transition")
    ap.add_argument("--statement-timeout", default="60s")
    ap.add_argument("--work-mem", default="16MB")
    args = ap.parse_args()

    logging.getLogger("km.claims.compare").setLevel(logging.CRITICAL)
    cfg: dict = {"contradiction": {}}

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(text("SET default_transaction_read_only = on"))
        conn.execute(text(f"SET statement_timeout = '{args.statement_timeout}'"))
        conn.execute(text(f"SET work_mem = '{args.work_mem}'"))
        tensions = [dict(r) for r in conn.execute(_TENSIONS_SQL).mappings().all()]
        wanted = sorted({cid for t in tensions for cid in (t["pole_claims"] or [])})
        claims = {
            r["claim_id"]: dict(r)
            for r in conn.execute(_CLAIMS_SQL, {"ids": wanted}).mappings().all()
        }

    db_hist = collections.Counter(t["ttype"] for t in tensions)
    rows: list[dict] = []
    skipped = collections.Counter()
    for t in tensions:
        poles = [claims.get(cid) for cid in (t["pole_claims"] or [])]
        if len(poles) != 2:
            skipped["not_two_poles"] += 1
            continue
        if any(p is None for p in poles):
            skipped["pole_claim_missing"] += 1
            continue
        a, b = poles
        verdicts = {
            "base": _verdict(a, b, normalize=False, veto=False, cfg=cfg),
            "scope": _verdict(a, b, normalize=True, veto=False, cfg=cfg),
            "veto": _verdict(a, b, normalize=False, veto=True, cfg=cfg),
            "both": _verdict(a, b, normalize=True, veto=True, cfg=cfg),
        }
        norm_a, coll_a = normalize_scope_keys(a["scope"])
        norm_b, coll_b = normalize_scope_keys(b["scope"])
        rows.append(
            {
                "tension_id": t["tension_id"],
                "db_ttype": t["ttype"],
                "impact": float(t["impact"]),
                "verdicts": verdicts,
                "scope_class_base": scope_compatibility(a["scope"], b["scope"]),
                "scope_class_norm": scope_compatibility(
                    a["scope"], b["scope"], normalize_keys=True
                ),
                "scope_keys": [sorted(a["scope"] or {}), sorted(b["scope"] or {})],
                "scope_keys_norm": [sorted(norm_a), sorted(norm_b)],
                "scope_key_collision": bool(coll_a or coll_b),
                "veto_reason": recurring_event_veto(
                    a["scope"], a["quote"], a["value_raw"], b["scope"], b["quote"], b["value_raw"]
                ),
                "value_type": [a["value_type"], b["value_type"]],
                "units": [
                    _canonical_unit((a["value_norm"] or {}).get("unit"))
                    if isinstance(a["value_norm"], dict)
                    else None,
                    _canonical_unit((b["value_norm"] or {}).get("unit"))
                    if isinstance(b["value_norm"], dict)
                    else None,
                ],
                "sis": [_si(a["value_norm"]), _si(b["value_norm"])],
                "raws": [a["value_raw"], b["value_raw"]],
                "attribute": a["attribute_surface"],
                "entity": a["entity_surface"],
                "cross_doc": a["doc_id"] != b["doc_id"],
            }
        )

    print(f"tensions in DB                          : {len(tensions)}")
    print(f"  by minted ttype                       : {dict(db_hist)}")
    print(f"two-pole pairs re-derivable             : {len(rows)}   skipped {dict(skipped)}")
    print()
    print("--- arm verdict histograms (re-derived, bounds envelope excluded) ---")
    for arm in ARMS:
        hist = collections.Counter(str(r["verdicts"][arm]) for r in rows)
        print(f"  {arm:6s}: {dict(sorted(hist.items()))}")
    print()

    print("--- transitions vs the BASE arm ---")
    for arm in ARMS[1:]:
        trans = collections.Counter(
            f"{r['verdicts']['base']} -> {r['verdicts'][arm]}"
            for r in rows
            if r["verdicts"]["base"] != r["verdicts"][arm]
        )
        print(f"  {arm}: {sum(trans.values())} changed")
        for label, n in trans.most_common():
            print(f"      {n:5d}  {label}")
            shown = [
                r
                for r in rows
                if r["verdicts"]["base"] != r["verdicts"][arm]
                and f"{r['verdicts']['base']} -> {r['verdicts'][arm]}" == label
            ][: args.examples]
            for r in shown:
                print(
                    f"          {r['tension_id'][:8]}  keys={r['scope_keys']}"
                    f" -> {r['scope_keys_norm']}  veto={r['veto_reason']}"
                    f"  attr={r['attribute']!r}  raws={r['raws']}"
                )
    print()

    # OI-332 / OI-142 AMENDED (session 80, finding E-08): the scope arm split by whether the
    # two poles share a source document. `scope_mismatch` is the verdict reached BEFORE any
    # value comparison — it means "not comparable", never "they disagree" — so the split is
    # what separates a real cross-source disagreement from a document's own sectioning of a
    # set. The E-final reading was derived POST HOC from a frozen pair replay because THIS
    # tool did not take it; it does now, for every arm, so the owed re-measure is one command.
    print("--- same-document / cross-document split (OI-332) ---")
    print(f"  {'ttype':20s} {'arm':6s} {'total':>7s} {'same-doc':>9s} {'cross-doc':>10s}")
    split_out: dict[str, dict[str, dict[str, int]]] = {}
    for arm in ARMS:
        per_arm = collections.Counter()
        for r in rows:
            v = r["verdicts"][arm]
            if v is None:
                continue
            per_arm[(v, "cross" if r["cross_doc"] else "same")] += 1
        for ttype in sorted({t for t, _ in per_arm}):
            same, cross = per_arm[(ttype, "same")], per_arm[(ttype, "cross")]
            total = same + cross
            split_out.setdefault(ttype, {})[arm] = {
                "total": total,
                "same_document": same,
                "cross_document": cross,
            }
            print(f"  {ttype:20s} {arm:6s} {total:7d} {same:9d} {cross:10d}")
    sm_same = split_out.get("scope_mismatch", {}).get("base", {}).get("same_document", 0)
    sm_total = split_out.get("scope_mismatch", {}).get("base", {}).get("total", 0)
    if sm_total:
        print(
            f"  BASE scope_mismatch is {sm_same / sm_total:.1%} same-document — the OI-332 "
            f"producer guard removes exactly those {sm_same} and no cross-document pair."
        )
    print()

    print("--- OI-142 scope-key normalization reach ---")
    reach = collections.Counter(
        f"{r['scope_class_base']} -> {r['scope_class_norm']}"
        for r in rows
        if r["scope_class_base"] != r["scope_class_norm"]
    )
    print(f"  pairs whose scope CLASS changes: {sum(reach.values())} of {len(rows)}")
    for label, n in reach.most_common():
        print(f"      {n:5d}  {label}")
    print(
        f"  pairs where a key collision refused normalization: "
        f"{sum(1 for r in rows if r['scope_key_collision'])}"
    )
    print()

    print("--- OI-140 recurring-event guard reach ---")
    fired = [r for r in rows if r["veto_reason"]]
    print(
        f"  pairs the guard would veto (of those that mint in BASE): "
        f"{sum(1 for r in fired if r['verdicts']['base'] is not None)} of {len(fired)} matches"
    )
    for r in fired[: args.examples]:
        print(
            f"      {r['tension_id'][:8]}  base={r['verdicts']['base']}  attr={r['attribute']!r}"
            f"  entity={r['entity']!r}  raws={r['raws']}"
        )
    print()

    print("--- OI-124 census: equal stored si, differing unit LABEL ---")
    oi124 = [
        r
        for r in rows
        if r["sis"][0] is not None
        and r["sis"][1] is not None
        and abs(r["sis"][0] - r["sis"][1])
        <= _DEFAULT_QUANTITY_TOLERANCE["rel"] * max(abs(r["sis"][0]), abs(r["sis"][1]), 1e-12)
        and r["units"][0] != r["units"][1]
    ]
    manufactured = [r for r in oi124 if r["verdicts"]["base"] == "hard"]
    print(f"  pairs in the class                    : {len(oi124)}")
    print(f"  STILL minting a hard tension          : {len(manufactured)}  (expected 0)")
    for r in (manufactured or oi124)[: args.examples]:
        print(
            f"      {r['tension_id'][:8]}  base={r['verdicts']['base']}  units={r['units']}"
            f"  si={r['sis']}  raws={r['raws']}"
        )

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                {
                    "db_ttype_histogram": dict(db_hist),
                    "pairs": len(rows),
                    "skipped": dict(skipped),
                    "arm_histograms": {
                        arm: dict(collections.Counter(str(r["verdicts"][arm]) for r in rows))
                        for arm in ARMS
                    },
                    # OI-332: the same-document / cross-document split, per arm, per ttype.
                    "same_cross_document_split": split_out,
                    "oi124_class": len(oi124),
                    "oi124_still_hard": len(manufactured),
                    "rows": rows,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
