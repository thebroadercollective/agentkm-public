#!/usr/bin/env python3
"""OI-71 acceptance evidence — read-only cross-script blocking replay (REPLACES an ingest run).

Every OI-71 code change is deterministic and model-free, so it is fully exercised by pushing every
distinct ``claims.entity_surface`` through the NEW ``translit_variants`` + trigram arms against the
CURRENT ``km.entity_aliases`` and comparing to the GOST-only baseline. No model plane, no writes,
runs in seconds.

For each distinct Cyrillic surface S it forms cross-SCRIPT candidate pairs (S ↔ an entity whose
matched alias sits in the opposite script) two ways:

  * **gost**  — the pre-OI-71 behaviour: probe ``gost_779b(S)`` against ``alias`` + ``alias_translit``;
  * **new**   — probe every ``translit_variants(S)`` member against ``alias`` + ``alias_translit`` +
                ``alias_translit_en`` (GOST + BGN/PCGN + exonym).

Each candidate is bucketed by its trigram similarity: accept ≥ ``resolution.accept_band`` (0.83),
review ``reject_band``..accept (0.65–0.83), reject below. The tool prints the band histogram for both
schemes and the named accept/review pairs, then ASSERTS (exit code) that ``Херсон``↔``Kherson`` and
``Энигма``↔``Enigma`` appear at similarity ≥ 0.99 under the NEW arm and NOT under GOST-only, and that
``Россия``↔``Russia`` is reachable via the exonym path.

    KM_DATABASE_URL=postgresql://.../km python eval/tools/cross_script_replay.py [--json OUT]

Expected on the crawl DB (measured 2026-07-21): gost 153 candidate pairs (2 accept / 3 review) →
new 250 (7 accept / 25 review). NUMBERS ARE DB-STATE-DEPENDENT — the pre-walk reset changes them;
the headline-pair + exonym assertions are the stable gate. Exits 0 on pass, 1 on fail.
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import text

from km.claims.translit import gost_779b, has_cyrillic, translit_variants
from km.common.config import cfg_value, load_config
from km.common.db import get_engine

_PG_TRGM_FLOOR = 0.3  # pg_trgm % operator's show_limit(); below this no candidate is generated.


def _match_entities(conn, probe: str, columns: list[str]) -> dict:
    """Return {entity_id: max_similarity} for entities whose alias/translit column trigram-matches
    ``probe`` above the pg_trgm floor. ``columns`` are fixed literals (never user input). Merged
    entities excluded."""
    greatest = ", ".join(f"similarity(coalesce(a.{c}, ''), :p)" for c in columns)
    where = " OR ".join(f"similarity(a.{c}, :p) > :floor" for c in columns)
    rows = conn.execute(
        text(
            f"SELECT a.entity_id, max(GREATEST({greatest})) AS score "
            "  FROM km.entity_aliases a JOIN km.entities e USING (entity_id) "
            f" WHERE e.status <> 'merged' AND ({where}) "
            "GROUP BY a.entity_id"
        ),
        {"p": probe, "floor": _PG_TRGM_FLOOR},
    ).all()
    return {r.entity_id: float(r.score) for r in rows}


def _entity_of_surface(conn, surface: str, language: str):
    """The entity_id(s) a surface's own claims bind to — excluded from cross-script pairs so we
    only count OTHER-entity bridges."""
    rows = conn.execute(
        text(
            "SELECT DISTINCT entity_id FROM km.claims "
            "WHERE entity_surface = :s AND language = :l AND entity_id IS NOT NULL"
        ),
        {"s": surface, "l": language},
    ).all()
    return {r.entity_id for r in rows}


def _band(score: float, accept: float, reject: float) -> str:
    if score >= accept:
        return "accept"
    if score >= reject:
        return "review"
    return "reject"


def replay(conn, accept: float = 0.83, reject: float = 0.65) -> dict:
    """Run the read-only replay; return a result dict (no writes)."""
    surfaces = conn.execute(
        text(
            "SELECT DISTINCT entity_surface, language FROM km.claims "
            "WHERE entity_surface ~ '[А-Яа-яЁёІіЇїЄєҐґ]'"
        )
    ).all()

    def scheme_result(new: bool) -> dict:
        hist = {"accept": 0, "review": 0, "reject": 0}
        pairs: list[tuple[str, str, float]] = []  # (surface, matched canonical_name, score)
        seen: set[tuple[str, str]] = set()
        for row in surfaces:
            s = row.entity_surface
            if not has_cyrillic(s):
                continue
            own = _entity_of_surface(conn, s, row.language)
            if new:
                probes = translit_variants(s)
                columns = ["alias", "alias_translit", "alias_translit_en"]
            else:
                probes = {gost_779b(s)}
                columns = ["alias", "alias_translit"]
            best: dict = {}
            for p in probes:
                for eid, score in _match_entities(conn, p, columns).items():
                    if eid in own:
                        continue
                    best[eid] = max(best.get(eid, 0.0), score)
            for eid, score in best.items():
                key = (s, str(eid))
                if key in seen:
                    continue
                seen.add(key)
                hist[_band(score, accept, reject)] += 1
                if score >= reject:
                    name = conn.execute(
                        text("SELECT canonical_name FROM km.entities WHERE entity_id = :e"),
                        {"e": eid},
                    ).scalar()
                    pairs.append((s, name, round(score, 3)))
        return {"histogram": hist, "candidate_pairs": len(seen), "named": sorted(pairs)}

    return {
        "gost": scheme_result(new=False),
        "new": scheme_result(new=True),
        "surfaces_examined": len(surfaces),
    }


def _pair_score(result_scheme: dict, cyr: str, latin: str) -> float:
    for s, name, score in result_scheme["named"]:
        if s == cyr and (name or "").casefold() == latin.casefold():
            return score
    return 0.0


def assert_headline(result: dict) -> list[str]:
    """Return a list of failure messages (empty == pass)."""
    failures: list[str] = []
    for cyr, latin in (("Херсон", "Kherson"), ("Энигма", "Enigma")):
        new_s = _pair_score(result["new"], cyr, latin)
        gost_s = _pair_score(result["gost"], cyr, latin)
        if new_s < 0.99:
            failures.append(f"{cyr}↔{latin} absent/low under NEW arm (score {new_s:.3f} < 0.99)")
        if gost_s >= 0.99:
            failures.append(
                f"{cyr}↔{latin} unexpectedly present under GOST-only (score {gost_s:.3f})"
            )
    rossiya = _pair_score(result["new"], "Россия", "Russia")
    if rossiya < reject_floor():
        failures.append(f"Россия↔Russia not reachable via exonym path (score {rossiya:.3f})")
    return failures


def reject_floor() -> float:
    return float(cfg_value(load_config().toml, "resolution.reject_band", 0.65))


def main() -> int:
    ap = argparse.ArgumentParser(description="OI-71 cross-script blocking replay (read-only).")
    ap.add_argument("--json", dest="out", default=None, help="Write the full result JSON here.")
    args = ap.parse_args()

    cfg = load_config().toml
    accept = float(cfg_value(cfg, "resolution.accept_band", 0.83))
    reject = float(cfg_value(cfg, "resolution.reject_band", 0.65))

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect() as conn:
        result = replay(conn, accept=accept, reject=reject)

    g, n = result["gost"], result["new"]
    print(f"surfaces examined (Cyrillic): {result['surfaces_examined']}")
    print(
        f"gost : {g['candidate_pairs']} pairs  "
        f"(accept {g['histogram']['accept']} / review {g['histogram']['review']} / "
        f"reject {g['histogram']['reject']})"
    )
    print(
        f"new  : {n['candidate_pairs']} pairs  "
        f"(accept {n['histogram']['accept']} / review {n['histogram']['review']} / "
        f"reject {n['histogram']['reject']})"
    )
    print("headline accept/review pairs under the NEW arm:")
    for s, name, score in n["named"]:
        if score >= reject:
            print(f"   {s!r} ↔ {name!r}  sim={score}")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        print(f"wrote {args.out}")

    failures = assert_headline(result)
    if failures:
        print("FAIL:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(
        "PASS: Херсон↔Kherson and Энигма↔Enigma bridged under the new arm; Россия↔Russia via exonym."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
