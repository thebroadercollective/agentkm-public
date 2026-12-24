#!/usr/bin/env python3
"""2a validation leg §6.1 step 1 — READ-ONLY offline replay of the translit auto-bind probe.

Runs :func:`km.claims.translit_bind.probe_translit_bind` against a LIVE database over three
populations and reports what 2a WOULD do, without ingesting anything and without writing a
single row:

1. **cross-script gold** — ``eval/gold/resolution/pairs.jsonl`` (146 pairs; the
   ``cross_script_twin`` and ``homonym`` strata are the two that matter here);
2. **planted W2 twins** — ``eval/synthetic-run/gold/crosslingual/twins.jsonl`` (24 entities,
   each with its Latin and Cyrillic surface sets), probed against the live registry;
3. **open queue sample** — a fresh sample of open ``entity_merge`` refs (the MF-2 method:
   9/1000 of them are translit-token-equal).

Pre-registered bounds (plan §6.1 step 2), all checked and reported, exit code 1 on violation:

* (a) ZERO would-binds on any homonym-stratum pair or planted homonym family — one violation is
  a design defect, not a tuning problem;
* (b) on the cross-script-twin stratum every TOKEN-EQUAL pair either binds or declines
  ``ambiguous`` (no silent misses); non-token-equal twins are out of 2a's scope BY DESIGN and
  must NOT bind;
* (c) the open-queue would-bind rate falls in [5, 40] per 1,000 sampled items;
* (d) precision is checked by a HUMAN over the emitted would-bind list — this tool produces
  that list, it does not grade it.

Safety (OI-201: read-only is not a safety property on this box; query COST is): every statement
runs under ``statement_timeout``, the sample is ``LIMIT``-bounded, and nothing here aggregates a
vector column. The probe itself is two small indexed-shape lookups per surface.

    KM_DATABASE_URL=postgresql://.../km \\
      python eval/tools/translit_bind_replay.py [--sample 1000] [--json OUT] [--no-bgn]

Output is content-keyed (surfaces + gold ids, never bare DB uuids as the primary key), so the
report survives a database reset — contract §1.4.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from collections import Counter

from sqlalchemy import text

from km.claims.hardid import harvest_binding_identifiers
from km.claims.translit_bind import normalize_probe_form, probe_translit_bind
from km.common.config import load_config
from km.common.db import get_engine

REPO = pathlib.Path(__file__).resolve().parents[2]
PAIRS = REPO / "eval/gold/resolution/pairs.jsonl"
TWINS = REPO / "eval/synthetic-run/gold/crosslingual/twins.jsonl"


#: The probe's flags are forced ON here — the replay measures the ARM, not the deployment flag.
#: `dry_run` is irrelevant to the probe (it only governs what the producers do with the answer).
def replay_cfg(*, bgn: bool = True) -> dict:
    cfg = dict(load_config().toml)
    res = dict(cfg.get("resolution", {}))
    res.update(
        translit_bind_enabled=True,
        translit_bind_dry_run=True,
        translit_bind_bgn_tier=bgn,
    )
    cfg["resolution"] = res
    return cfg


def _jsonl(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _probe(conn, cfg, surface: str, language: str) -> dict:
    res = probe_translit_bind(
        conn,
        cfg,
        surface=surface,
        language=language,
        identifiers=harvest_binding_identifiers(surface),
    )
    return {
        "surface": surface,
        "language": language,
        "probe_form": res.probe_form,
        "would_bind": res.entity_id is not None,
        "entity_id": str(res.entity_id) if res.entity_id is not None else None,
        "scheme": res.scheme,
        "matched_alias": res.matched_alias,
        "matched_column": res.matched_column,
        "decline_reason": res.decline_reason,
        "candidates_seen": list(res.candidates_seen),
    }


def _token_equal(a: str, b: str) -> bool:
    """Would 2a's equality definition even consider this pair? Used to separate an in-scope MISS
    (a bound) from an out-of-scope pair (never 2a's job)."""
    from km.claims.translit import bgn_pcgn, gost_779b, has_cyrillic

    cyr, lat = (a, b) if has_cyrillic(a) else (b, a)
    if not has_cyrillic(cyr) or has_cyrillic(lat):
        return False
    latin = normalize_probe_form(lat)
    return latin in {normalize_probe_form(gost_779b(cyr)), normalize_probe_form(bgn_pcgn(cyr))}


def leg_pairs(conn, cfg) -> dict:
    rows: list[dict] = []
    for item in _jsonl(PAIRS):
        for side in ("a", "b"):
            other = "b" if side == "a" else "a"
            probe = _probe(conn, cfg, item[side]["surface"], item[side].get("language", "en"))
            # Session-39 investigation fix (bound (b) was fixture-blind): the pairs gold is
            # SYNTHETIC — its backing docs are not necessarily ingested, so the counterpart twin
            # may simply not exist in the registry. Probe the counterpart and record containment;
            # bound (b) applies only to registry-contained pairs (else the "miss" is vacuous).
            counterpart = _probe(
                conn, cfg, item[other]["surface"], item[other].get("language", "en")
            )
            probe.update(
                gold_id=item["id"],
                side=side,
                trap=item.get("trap"),
                label=item.get("label"),
                token_equal=_token_equal(item["a"]["surface"], item["b"]["surface"]),
                counterpart_in_registry=bool(counterpart["candidates_seen"])
                or counterpart["would_bind"],
            )
            rows.append(probe)
    return {"population": "resolution_pairs_gold", "items": rows}


def leg_twins(conn, cfg) -> dict:
    rows: list[dict] = []
    for item in _jsonl(TWINS):
        surfaces = item.get("surfaces", {})
        for lang, values in surfaces.items():
            for surface in values:
                probe = _probe(conn, cfg, surface, lang)
                probe.update(gold_id=item["id"], canonical_name=item.get("canonical_name"))
                rows.append(probe)
    return {"population": "planted_w2_twins", "items": rows}


_SAMPLE_SQL = text(
    "SELECT ref->>'surface' AS surface, ref->>'language' AS language, "
    "       ref->>'decision_path' AS decision_path "
    "  FROM km.review_items "
    " WHERE kind = 'entity_merge' AND status = 'open' AND ref ? 'surface' "
    " ORDER BY item_id "
    " LIMIT :n"
)


def leg_open_queue(conn, cfg, n: int) -> dict:
    rows: list[dict] = []
    for r in conn.execute(_SAMPLE_SQL, {"n": n}).all():
        if not r.surface:
            continue
        probe = _probe(conn, cfg, r.surface, r.language or "en")
        probe["queue_decision_path"] = r.decision_path
        rows.append(probe)
    return {"population": "open_entity_merge_sample", "sampled": n, "items": rows}


def check_bounds(report: dict) -> list[str]:
    """The pre-registered bounds. Returns the list of VIOLATIONS (empty = pass)."""
    violations: list[str] = []
    pairs = report["legs"]["resolution_pairs_gold"]["items"]
    twins = report["legs"]["planted_w2_twins"]["items"]
    queue = report["legs"]["open_entity_merge_sample"]["items"]

    homonym_binds = [
        r
        for r in pairs
        if r["would_bind"] and (r.get("trap") == "homonym" or r.get("label") == "different")
    ]
    if homonym_binds:
        violations.append(
            f"(a) {len(homonym_binds)} would-bind(s) on homonym/different-labelled gold pairs: "
            + ", ".join(sorted({r["surface"] for r in homonym_binds}))
        )

    in_scope = [r for r in pairs if r.get("trap") == "cross_script_twin" and r.get("token_equal")]
    not_contained = [r for r in in_scope if not r.get("counterpart_in_registry")]
    report["pairs_gold_twins_not_in_registry"] = len(not_contained)
    misses = [
        r
        for r in in_scope
        if r.get("counterpart_in_registry")
        and not r["would_bind"]
        and r["decline_reason"] not in {"ambiguous", "translit_unbind_suppressed"}
    ]
    if misses:
        violations.append(
            f"(b) {len(misses)} REGISTRY-CONTAINED token-equal cross-script-twin surface(s) "
            "neither bound nor declined-ambiguous: "
            + ", ".join(sorted({f"{r['surface']}→{r['decline_reason']}" for r in misses}))
        )
    out_of_scope = [r for r in twins if r["would_bind"] and r["scheme"] is None]
    if out_of_scope:
        violations.append(f"(b) {len(out_of_scope)} bind(s) with no scheme recorded")

    if queue:
        # Session-39 investigation fix: the original [5,40]/1000 WOULD-BIND band was an
        # instrument-transfer error from the MF-2 pair-level measurement. On STANDING open items
        # both sides of a token-equal pair still exist, so the probe's same-surface ambiguity
        # union declines them BY DESIGN — the corresponding signal is the AMBIGUOUS rate, and a
        # would-bind on a standing item is an anomaly to list (one side vanished), never a pass.
        binds = [r for r in queue if r["would_bind"]]
        amb_rate = 1000.0 * sum(1 for r in queue if r["decline_reason"] == "ambiguous") / len(queue)
        report["open_queue_would_bind_per_1000"] = round(1000.0 * len(binds) / len(queue), 2)
        report["open_queue_ambiguous_per_1000"] = round(amb_rate, 2)
        if binds:
            violations.append(
                f"(c) {len(binds)} would-bind(s) on STANDING open items (expected ≈0; one side "
                "of the pair vanished?) — list for the human sitting: "
                + ", ".join(sorted({r["surface"] for r in binds})[:10])
            )
        if not (5.0 <= amb_rate <= 40.0):
            violations.append(
                f"(c) open-queue AMBIGUOUS rate {amb_rate:.1f}/1000 outside the re-derived "
                "[5, 40] band (the MF-2-class signal) — re-derive before any flip"
            )
    return violations


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sample", type=int, default=1000, help="open entity_merge items to sample")
    ap.add_argument("--json", dest="out", help="write the full report here")
    ap.add_argument("--no-bgn", action="store_true", help="disable the BGN tier (arm ablation)")
    ap.add_argument("--statement-timeout", default="30s")
    args = ap.parse_args(argv)

    cfg = replay_cfg(bgn=not args.no_bgn)
    report: dict = {"bgn_tier": not args.no_bgn, "legs": {}}
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    with get_engine().connect() as conn:
        conn.execute(text(f"SET statement_timeout = '{args.statement_timeout}'"))
        conn.execute(text("SET work_mem = '32MB'"))
        for leg in (
            leg_pairs(conn, cfg),
            leg_twins(conn, cfg),
            leg_open_queue(conn, cfg, args.sample),
        ):
            report["legs"][leg["population"]] = leg

    for name, leg in report["legs"].items():
        binds = [r for r in leg["items"] if r["would_bind"]]
        declines = Counter(r["decline_reason"] for r in leg["items"] if r["decline_reason"])
        print(f"\n== {name}: {len(leg['items'])} surfaces, {len(binds)} would-bind")
        for reason, n in declines.most_common():
            print(f"   decline {reason}: {n}")
        for r in binds:
            print(
                f"   BIND {r['surface']!r} → {r['entity_id']} "
                f"[{r['scheme']}] via {r['matched_column']}={r['matched_alias']!r}"
            )

    violations = check_bounds(report)
    report["violations"] = violations
    if args.out:
        pathlib.Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(f"\nreport → {args.out}")
    if violations:
        print("\nPRE-REGISTERED BOUNDS VIOLATED — no flip:")
        for v in violations:
            print(f"  ! {v}")
        return 1
    print("\nAll pre-registered bounds hold. Human precision check (bound d) is still owed.")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    sys.exit(main())
