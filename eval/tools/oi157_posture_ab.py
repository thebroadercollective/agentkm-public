"""OI-157 / OI-146 posture A/B — OLD vs NEW ``values_conflict`` over the live tension poles.

READ-ONLY by construction: the connection sets ``default_transaction_read_only = on`` AND
SQLAlchemy's ``postgresql_readonly`` execution option. This tool never writes, and it never
touches the model plane.

**What it measures.** For every tension whose two poles are both ``value_type='quantity'``
(the blast-radius method of the session-19 measurement), it pulls both poles' ``value_norm``
plus the attribute tolerance the engine would have used, and evaluates:

* **OLD** — the pre-2026-08-01 quantity arm, reproduced verbatim below: trust the model's
  ``si``; return CONFLICT whenever the two canonical unit LABELS differ, before comparing any
  value.
* **NEW** — the shipped :func:`km.claims.compare.values_conflict`, which recomputes both poles
  from ``(mag, unit)`` via :mod:`km.claims.si_units` and abstains when either side is
  unresolvable.

The delta table is the owner-required posture record for the pre-run fix. Note the verdicts
are the *value-conflict* verdicts, not the full engine: a tension can also be minted by scope
mismatch or a bounds envelope, so "now agrees / now abstains" is an upper bound on the number
of tensions that would stop minting, and the script reports the scope class alongside.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/oi157_posture_ab.py [--json OUT.json] [--limit-ids N]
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
    scope_compatibility,
    values_conflict,
)
from km.claims.si_units import si_recompute  # noqa: E402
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
           c.attribute_surface, c.entity_surface, d.filename,
           a.tolerance AS tolerance
    FROM km.claims c
    JOIN km.attributes a ON a.attribute_id = c.attribute_id
    JOIN km.documents d ON d.doc_id = c.doc_id
    WHERE c.claim_id = ANY(:ids)
    """
)


# --------------------------------------------------------------------------------- OLD arm
def old_values_conflict(norm_a, norm_b, tolerance) -> bool | None:
    """The quantity arm of ``values_conflict`` EXACTLY as it stood before 2026-08-01.

    Kept as a local copy on purpose: an A/B that called the shipped function for both arms
    would measure nothing.
    """
    if not isinstance(norm_a, dict) or not isinstance(norm_b, dict):
        return None
    si_a = norm_a.get("si")
    si_b = norm_b.get("si")
    if si_a is None or si_b is None:
        return None
    if isinstance(si_a, bool) or isinstance(si_b, bool):
        return None
    if not isinstance(si_a, int | float) or not isinstance(si_b, int | float):
        return None
    canon_a = _canonical_unit(norm_a.get("unit"))
    canon_b = _canonical_unit(norm_b.get("unit"))
    if canon_a != canon_b:
        return True  # the label shortcut: no value was ever compared
    tolerance = tolerance or {}
    diff = abs(si_a - si_b)
    if "abs" in tolerance:
        return diff > tolerance["abs"]
    rel = tolerance.get("rel", _DEFAULT_QUANTITY_TOLERANCE["rel"])
    return diff > rel * max(abs(si_a), abs(si_b))


def new_reason(norm_a, norm_b) -> tuple[str, list[str | None]]:
    """Why the NEW arm reached its verdict, plus the two recomputed dimension strings."""
    ra = si_recompute((norm_a or {}).get("mag"), (norm_a or {}).get("unit"))
    rb = si_recompute((norm_b or {}).get("mag"), (norm_b or {}).get("unit"))
    dims = [ra.dimension if ra else None, rb.dimension if rb else None]
    if ra is None or rb is None:
        canon_equal = _canonical_unit((norm_a or {}).get("unit")) == _canonical_unit(
            (norm_b or {}).get("unit")
        )
        return ("same_label_magnitude_fallback" if canon_equal else "unresolvable_unit"), dims
    if ra.dimension != rb.dimension:
        return "dimension_mismatch", dims
    return "value_compared", dims


def _label(verdict) -> str:
    return {True: "conflict", False: "agree", None: "abstain"}[verdict]


def _transition(old, new) -> str:
    if old == new:
        return f"unchanged:{_label(old)}"
    return f"{_label(old)}->{_label(new)}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", type=Path, help="write the full per-tension record here")
    ap.add_argument("--limit-ids", type=int, default=12, help="tension ids printed per row")
    args = ap.parse_args()

    # The NEW arm logs a WARNING on every cross-dimension pair; that is signal for the engine,
    # noise for a census.
    logging.getLogger("km.claims.compare").setLevel(logging.CRITICAL)

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(text("SET default_transaction_read_only = on"))
        tensions = [dict(r) for r in conn.execute(_TENSIONS_SQL).mappings().all()]
        wanted = sorted({cid for t in tensions for cid in (t["pole_claims"] or [])})
        claims = {
            r["claim_id"]: dict(r)
            for r in conn.execute(_CLAIMS_SQL, {"ids": wanted}).mappings().all()
        }

    rows: list[dict] = []
    for t in tensions:
        poles = [claims.get(cid) for cid in (t["pole_claims"] or [])]
        if len(poles) != 2 or any(p is None for p in poles):
            continue
        a, b = poles
        if a["value_type"] != "quantity" or b["value_type"] != "quantity":
            continue
        tol = a["tolerance"] or {}
        old = old_values_conflict(a["value_norm"], b["value_norm"], tol)
        new = values_conflict("quantity", a["value_norm"], b["value_norm"], tol, {})
        reason, dims = new_reason(a["value_norm"], b["value_norm"])
        old_label_shortcut = bool(
            old is True
            and _canonical_unit((a["value_norm"] or {}).get("unit"))
            != _canonical_unit((b["value_norm"] or {}).get("unit"))
        )
        rows.append(
            {
                "tension_id": t["tension_id"],
                "ttype": t["ttype"],
                "status": t["status"],
                "dismissed_spurious": t["dismissed_spurious"],
                "impact": float(t["impact"]),
                "scope_class": scope_compatibility(a["scope"], b["scope"]),
                "old": _label(old),
                "new": _label(new),
                "transition": _transition(old, new),
                "old_was_label_shortcut": old_label_shortcut,
                "new_reason": reason,
                "new_dims": dims,
                "units": [
                    (a["value_norm"] or {}).get("unit"),
                    (b["value_norm"] or {}).get("unit"),
                ],
                "mags": [
                    (a["value_norm"] or {}).get("mag"),
                    (b["value_norm"] or {}).get("mag"),
                ],
                "sis": [(a["value_norm"] or {}).get("si"), (b["value_norm"] or {}).get("si")],
                "raws": [a["value_raw"], b["value_raw"]],
                "langs": [a["language"], b["language"]],
                "attribute": a["attribute_surface"],
                "entity": a["entity_surface"],
            }
        )

    hard = [r for r in rows if r["ttype"] == "hard"]
    other = [r for r in rows if r["ttype"] != "hard"]

    print(f"tensions total                          : {len(tensions)}")
    print(f"tensions with TWO quantity poles         : {len(rows)}  (hard {len(hard)})")
    shortcut = [r for r in rows if r["old_was_label_shortcut"]]
    print(
        f"  of which OLD verdict came from the      : {len(shortcut)}"
        f"  (hard {sum(1 for r in shortcut if r['ttype'] == 'hard')})"
    )
    print("  unit-LABEL shortcut (no value compared)")
    print()

    header = f"{'transition':28} {'all':>6} {'hard':>6} {'other':>6}   tension ids (hard first)"
    print(header)
    print("-" * len(header))
    counts = collections.Counter(r["transition"] for r in rows)
    for transition, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        sub = [r for r in rows if r["transition"] == transition]
        sub_hard = [r for r in sub if r["ttype"] == "hard"]
        ids = [r["tension_id"][:8] for r in sub_hard] + [
            r["tension_id"][:8] for r in sub if r["ttype"] != "hard"
        ]
        shown = " ".join(ids[: args.limit_ids])
        more = f" (+{len(ids) - args.limit_ids} more)" if len(ids) > args.limit_ids else ""
        print(
            f"{transition:28} {len(sub):>6} {len(sub_hard):>6} "
            f"{len(sub) - len(sub_hard):>6}   {shown}{more}"
        )

    print()
    print("HARD tensions that change verdict (full detail):")
    for r in hard:
        if r["old"] == r["new"]:
            continue
        print(
            f"  {r['tension_id'][:8]} {r['old']:>8} -> {r['new']:<8} "
            f"impact {r['impact']:6.2f}  scope={r['scope_class']}  attr={r['attribute'][:40]!r}"
        )
        for i in (0, 1):
            print(
                f"      [{r['langs'][i]}] raw={str(r['raws'][i])[:38]!r:42} "
                f"mag={r['mags'][i]!r:>14} unit={r['units'][i]!r:16} si={r['sis'][i]!r}"
            )

    # Latent exposure: how often the model's si disagreed with the deterministic recomputation
    # even where the VERDICT happens to be unchanged. (Percent-valued claims are excluded: the
    # extractor's "85% -> si 85" convention differs from this table's fraction convention by a
    # fixed 100x and is not an arithmetic error.)
    drifted = 0
    poles_checked = 0
    for r in rows:
        for i in (0, 1):
            si, mag, unit = r["sis"][i], r["mags"][i], r["units"][i]
            rec = si_recompute(mag, unit)
            if rec is None or not isinstance(si, int | float) or isinstance(si, bool):
                continue
            if unit is not None and str(unit).strip().casefold() in {"%", "percent", "pct"}:
                continue
            poles_checked += 1
            if rec.value == 0 or si == 0:
                drifted += int(rec.value != si)
            elif not (0.98 <= si / rec.value <= 1.02):
                drifted += 1
    pct = (drifted / poles_checked * 100) if poles_checked else 0.0
    print()
    print(
        f"latent si exposure: {drifted}/{poles_checked} tension poles ({pct:.1f}%) carry a "
        "model si that\n  disagrees with the deterministic recomputation by >2% "
        "(verdict-changing or not)"
    )

    print()
    print("The OLD label-shortcut subset (verdict reached WITHOUT comparing any value) —")
    print("what the NEW arm does with it:")
    sub_header = f"{'new reason':32} {'new verdict':>12} {'all':>6} {'hard':>6}"
    print(sub_header)
    print("-" * len(sub_header))
    key = collections.Counter((r["new_reason"], r["new"], r["ttype"] == "hard") for r in shortcut)
    for (reason, verdict, is_hard), _n in sorted(key.items()):
        if is_hard:
            continue
        n_all = key[(reason, verdict, False)] + key[(reason, verdict, True)]
        print(f"{reason:32} {verdict:>12} {n_all:>6} {key[(reason, verdict, True)]:>6}")
    for (reason, verdict, is_hard), n in sorted(key.items()):
        if is_hard and (reason, verdict, False) not in key:
            print(f"{reason:32} {verdict:>12} {n:>6} {n:>6}")

    print()
    print("Summary by ttype:")
    for name, sub in (("hard", hard), ("other", other), ("all", rows)):
        c = collections.Counter(r["transition"] for r in sub)
        still = sum(v for k, v in c.items() if k == "unchanged:conflict")
        now_agree = sum(v for k, v in c.items() if k.endswith("->agree"))
        now_abstain = sum(v for k, v in c.items() if k.endswith("->abstain"))
        now_conflict = sum(v for k, v in c.items() if k.endswith("->conflict"))
        print(
            f"  {name:6} n={len(sub):<5} still-conflict={still:<5} now-agree={now_agree:<5} "
            f"now-abstain={now_abstain:<5} newly-conflict={now_conflict}"
        )

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {args.json} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
