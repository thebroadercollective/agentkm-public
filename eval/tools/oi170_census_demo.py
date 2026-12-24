#!/usr/bin/env python
"""A6 / OI-170 — the D-IMPL-191 demonstration for the standing false-merge census.

Four legs. Legs 1-3 are the demonstration proper: a behavioural delta shown to beat its target
cases OFFLINE, on frozen material, before it enters an unrepeatable re-ingest. Leg 4 is not a
demonstration at all — it is the pre-reset COMPARATOR, a live bounded read of corpus A taken
while corpus A still exists.

    leg 1  recall of aperture A's rule on the historical false-merge population
           (the 28 transcribed OI-170 §4.3 divert events). Pre-registered target: 28/28.
    leg 2  silence on the negative fence already pinned in the guard's own tests
           (EN plurals, RU case endings, DE adjective inflection, Cyrillic/Latin homoglyphs).
           Pre-registered target: 0 flags.
    leg 3  the VERDICT FUNCTION's response to a missing / unknown stamp, on a reconstruction
           of the pre-2026-08-07 arrangement (the year veto reachable only from
           `decide_with_llm`, so the two `resolve`-path arms were unguarded — 16,334 of 27,670
           binds = 60 %): it must FAIL and NAME both paths, and must PASS on today's measured
           distribution stamped by the deployed table.

           ⚠ READ WHAT THIS IS (review F4). The pre-2026-08-07 `guards: None` labels are an
           AUTHOR RECONSTRUCTION, not a ledger read: in that era the stamp did not exist, so
           NO row carried the key — and the same is true of any pre-stamp ledger, guarded or
           not (corpus A itself, the guarded "known-better" corpus, reads
           `{"<missing>": 16651}` under this very function). So this leg shows the verdict
           function responding to a missing/unknown stamp and to the labels it is handed. It
           does NOT show the deployed check separating an UNGUARDED resolver from a
           GUARDED-BUT-UNSTAMPED one, and no ledger read can: that is exactly why the epoch row
           exists. The construct-validity (d) evidence for the GATE is the stamp MECHANISM (the
           three ref builders), the AST closure test and the mutation run — not this leg.
    leg 4  the pre-reset baseline of every aperture on live corpus A, frozen to
           `baseline-corpusA.json` with the commit sha and the read timestamps.

Usage (from the repo root, env inline):

    PYTHONPATH=$PWD/src KM_DATABASE_URL=... python eval/tools/oi170_census_demo.py \\
        --out eval/reports/session-74/a6-false-merge-census [--skip-live]

Leg 4 reads the LIVE database named by ``KM_DATABASE_URL``. It is read-only, every statement is
primary-key bracketed and LIMITed, and it runs under ``SET LOCAL statement_timeout='5s'``
(OI-201: on this box read-only is not a safety property, query COST is). ``--skip-live`` runs
legs 1-3 only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.claims import false_merge_census as census
from km.claims.decide import designator_veto_reason

# ------------------------------------------------------------------------------------------
# frozen material
# ------------------------------------------------------------------------------------------
#: The negative fence, copied from the guard's own tests (tests/unit/claims/
#: test_designator_veto.py MORPHOLOGY_PAIRS + CROSS_SCRIPT_PAIRS) so this tool can be run
#: without pytest. A pair here that starts flagging means the instrument has begun
#: manufacturing its own alarm: 170 of the census's 203 in-entity suffix pairs were legitimate
#: folding.
FENCE_PAIRS: tuple[tuple[str, str], ...] = (
    ("vaccines", "vaccine"),
    ("Ferraris", "Ferrari"),
    ("гидроагрегата", "гидроагрегат"),
    ("установки", "установка"),
    ("Große", "Großer Preis von Japan"),
    ("Großer Preis von Deutschland", "Große Preis von Deutschland"),
    ("М4272", "M4272"),
    ("С00105", "S00105"),
    ("Россия", "Russia"),
)

#: Leg 3's KNOWN-WORSE world: the bind distribution of the run corpus as it stood before
#: 2026-08-07, when `pre_accept_veto` was reachable only from `decide_with_llm`. Numbers from
#: docs/progress/session-24/oi170-root-cause.md §3.2. Under that arrangement the two
#: `resolve`-path arms wrote NO disposition at all — which the ledger records as a missing key.
PRE_20260807_DISTRIBUTION: tuple[dict[str, Any], ...] = (
    {
        "action": "resolver.bind",
        "decision_path": "resolve",
        "producer": "relate",
        "guards": None,
        "n": 11_550,
    },
    {
        "action": "resolver.bind",
        "decision_path": "resolve",
        "producer": "resolve",
        "guards": None,
        "n": 4_784,
    },
    {
        "action": "resolver.bind",
        "decision_path": "two_high_llm",
        "producer": "resolve",
        "guards": "hooked",
        "n": 5_404,
    },
    {
        "action": "resolver.bind",
        "decision_path": "provisional_dedup",
        "producer": "relate",
        "guards": "exempt_re_encounter",
        "n": 5_932,
    },
)

#: Leg 3's KNOWN-BETTER world: the six (decision_path, producer) pairs measured on live corpus
#: A on 2026-09-07, each stamped with the disposition the deployed table gives it.
TODAY_DISTRIBUTION: tuple[tuple[str, str, int], ...] = (
    ("resolve", "relate", 7_898),
    ("provisional_dedup", "relate", 3_518),
    ("two_high_llm", "resolve", 2_534),
    ("resolve", "resolve", 2_283),
    ("cross_language_coalesce", "resolve", 245),
    ("provisional_dedup", "resolve", 167),
)


def _git_sha() -> str:
    """``<short sha>``, or ``<short sha>-dirty`` when TRACKED files differ from that commit.

    The dirtiness half is review round-2 F3: round 2 stamped these artefacts ``422664ec`` while
    the tool that produced them existed only in the working tree, so the label named a tree that
    did not produce the numbers. A provenance stamp nobody can falsify is worth less than none —
    this one falsifies itself. Untracked files (a scratchpad, the gitignored data trees an
    isolation worktree symlinks in) are NOT dirtiness: they cannot change what the tool computed.
    """
    try:
        sha = subprocess.run(  # noqa: S603 — fixed argv, no shell, no user input
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        ).stdout.strip()
        if not sha:
            return ""
        dirty = subprocess.run(  # noqa: S603 — fixed argv, no shell, no user input
            ["git", "status", "--porcelain", "--untracked-files=no"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        ).stdout.strip()
        return f"{sha}-dirty" if dirty else sha
    except OSError:
        return ""


# ------------------------------------------------------------------------------------------
# legs
# ------------------------------------------------------------------------------------------
def leg1_recall() -> dict[str, Any]:
    """Aperture A's rule against the 28 transcribed OI-170 §4.3 divert events.

    The rows are read out of the frozen fixture in
    ``eval/tools/adjudication_canaries_export.py`` (never edited by this lane); the four
    ``excluded=True`` rows are replayed too — they are excluded from the canary EXPORT for an
    unrelated reason (an empty LEFT side), not because the census disowns them.
    """
    from adjudication_canaries_export import OI170_CENSUS  # type: ignore[import-not-found]

    per_class: Counter[str] = Counter()
    hits_per_class: Counter[str] = Counter()
    misses: list[dict[str, str]] = []
    for row in OI170_CENSUS:
        per_class[row.klass] += 1
        reason = designator_veto_reason(row.surface, [row.target])
        if reason is None:
            misses.append(
                {
                    "audit_id": str(row.audit_id),
                    "surface": row.surface,
                    "target": row.target,
                    "class": row.klass,
                }
            )
        else:
            hits_per_class[row.klass] += 1
    total = sum(per_class.values())
    hits = sum(hits_per_class.values())
    return {
        "target": "28/28 flagged",
        "population": total,
        "flagged": hits,
        "by_class": {
            k: {"n": per_class[k], "flagged": hits_per_class[k]} for k in sorted(per_class)
        },
        "misses": misses,
        "pass": hits == total and total == 28,
    }


def leg2_fence() -> dict[str, Any]:
    """The same rule over the negative fence. Both directions, as the guard's tests do."""
    flagged: list[dict[str, str]] = []
    for left, right in FENCE_PAIRS:
        for a, b in ((left, right), (right, left)):
            reason = designator_veto_reason(a, [b])
            if reason is not None:
                flagged.append({"left": a, "right": b, "reason": reason})
    return {
        "target": "0 flags",
        "pairs": len(FENCE_PAIRS) * 2,
        "flagged": len(flagged),
        "examples": flagged,
        "pass": not flagged,
    }


def leg3_known_worse_vs_better() -> dict[str, Any]:
    """The verdict function's response to a missing/unknown stamp (review F4 re-labels this).

    NOT a demonstration that the deployed check separates an unguarded resolver from a guarded
    one: the pre-2026-08-07 world's `guards: None` labels are an author reconstruction, and a
    pre-stamp ledger fails this check whether its resolver was guarded or not. The gate's (d)
    evidence is the stamp mechanism plus the AST-closure and mutation runs; this leg pins that
    the verdict function fails OPEN-LOUD on a missing key and passes on a fully stamped
    distribution.
    """
    worse = census.coverage_verdict(PRE_20260807_DISTRIBUTION)
    better = census.coverage_verdict(
        [
            {
                "action": "resolver.bind",
                "decision_path": path,
                "producer": producer,
                "guards": census.guard_disposition(path),
                "n": n,
            }
            for path, producer, n in TODAY_DISTRIBUTION
        ]
    )
    worse_offenders = worse["missing_guards"] + worse["unknown_paths"] + worse["disagreeing_paths"]
    better_offenders = (
        better["missing_guards"] + better["unknown_paths"] + better["disagreeing_paths"]
    )
    unguarded = sum(int(o["n"]) for o in worse_offenders)
    named = {(o["decision_path"], o["producer"]) for o in worse_offenders}
    return {
        "target": "FAIL on the pre-2026-08-07 arrangement naming both resolve-path arms; "
        "PASS on today's",
        "what_this_is": (
            "the VERDICT FUNCTION's response to a missing/unknown stamp. The pre-2026-08-07"
            " `guards: None` labels are an author reconstruction (the stamp did not exist"
            " then); any pre-stamp ledger fails this check, guarded or not — corpus A itself"
            " reads {'<missing>': 16651} under the same function. It is NOT evidence that the"
            " deployed check separates an unguarded resolver from a guarded-but-unstamped one,"
            " which no ledger read can do — hence the epoch row. The gate's (d) evidence is the"
            " stamp mechanism (three ref builders) + the AST closure test + the mutation run."
        ),
        "known_worse": {
            "verdict": "FAIL" if worse_offenders else "PASS",
            "binds": worse["post_epoch_binds"],
            "undispositioned_binds": unguarded,
            "share": round(unguarded / worse["post_epoch_binds"], 4),
            "named_pairs": sorted(f"{p}/{q}" for p, q in named),
            "detail": census.coverage_detail(worse),
        },
        "known_better": {
            "verdict": "FAIL" if better_offenders else "PASS",
            "binds": better["post_epoch_binds"],
            "undispositioned_binds": 0,
            "by_disposition": better["by_disposition"],
            "detail": census.coverage_detail(better),
        },
        "pass": bool(worse_offenders)
        and not better_offenders
        and named == {("resolve", "relate"), ("resolve", "resolve")},
    }


def leg4_live_baseline() -> dict[str, Any]:
    """The pre-reset comparator: every aperture on the database ``KM_DATABASE_URL`` names.

    Read-only and bounded. The corpus this reads is about to be dropped by the E-final reset,
    so this is the last observation on that substrate — the E-final post-drain census cites
    this file as its comparator. The DSN comes from the environment on purpose: there is no
    ``--dsn`` flag, so pointing this at a database is a deliberate act by whoever set the env.
    """
    from sqlalchemy import text

    from km.common.config import driver_dsn, load_config
    from km.common.db import make_engine

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = make_engine(load_config())
    started = datetime.now(UTC)
    with engine.connect() as conn, conn.begin():
        url = str(conn.engine.url).rsplit("@", 1)[-1]
        payload = census.build_payload(conn, limit=200_000, statement_timeout="5s")
        audit_rows = conn.execute(
            text("SELECT count(*) FROM (SELECT 1 FROM km.audit_log LIMIT 2000000) t")
        ).scalar_one()
    return {
        "read_started_utc": started.isoformat(timespec="seconds"),
        "read_finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": url,
        "audit_log_rows": int(audit_rows),
        "payload": payload,
    }


# ------------------------------------------------------------------------------------------
# report
# ------------------------------------------------------------------------------------------
_NO_EPOCH = "NONE — coverage reads UNKNOWN (the epoch row is written at deploy)"


def _bracket(aperture: dict[str, Any]) -> str:
    """Review round-2 F4: an aperture read with no epoch row is a WHOLE-LEDGER reading, and the
    frozen comparator has to say so on the line, not only in a footnote."""
    return census.WHOLE_LEDGER_PREFIX if aperture.get("whole_ledger") else ""


def _markdown(result: dict[str, Any]) -> str:
    legs = result["legs"]
    lines = [
        "# A6 / OI-170 — false-merge census demonstration",
        "",
        f"Generated {result['generated_utc']} · commit `{result['commit']}` · "
        f"census `{result['census_version']}`",
        "",
        "`commit` is the tree the TOOL ran at, and carries `-dirty` if tracked files differed "
        "from it (review round-2 F3). The artefacts themselves are committed in the NEXT "
        "commit, so a clean stamp naming the parent of the commit that adds them is the "
        "expected shape.",
        "",
        "Legs 1-3 are the D-IMPL-191 demonstration (frozen material, offline). Leg 4 is the "
        "PRE-RESET COMPARATOR, not a demonstration: a bounded live read of corpus A, taken "
        "while corpus A still exists.",
        "",
        "| leg | what | pre-registered target | result |",
        "|---|---|---|---|",
    ]
    labels = {
        "leg1_recall": "recall on the 28 historical divert events",
        "leg2_fence": "silence on the negative fence",
        "leg3_gate": (
            "the verdict function fails LOUD on a missing stamp (NOT a guarded-vs-unguarded "
            "separation — see the leg)"
        ),
    }
    for key, label in labels.items():
        leg = legs.get(key) or {}
        verdict = "PASS" if leg.get("pass") else "FAIL"
        lines.append(f"| {key[3]} | {label} | {leg.get('target', '')} | **{verdict}** |")
    lines.append("")

    leg1 = legs["leg1_recall"]
    lines += [
        "## Leg 1 — recall on the historical population",
        "",
        f"{leg1['flagged']} / {leg1['population']} flagged by the DEPLOYED rule "
        "(`decide.designator_veto_reason` — one rule, so the census can never disagree with "
        "the guard it monitors).",
        "",
        "| class | n | flagged |",
        "|---|---|---|",
    ]
    for klass, counts in leg1["by_class"].items():
        lines.append(f"| {klass} | {counts['n']} | {counts['flagged']} |")
    if leg1["misses"]:
        lines += ["", "**Misses:**", ""]
        for miss in leg1["misses"]:
            lines.append(f"* `{miss['surface']}` -> `{miss['target']}` ({miss['class']})")
    lines.append("")

    leg2 = legs["leg2_fence"]
    lines += [
        "## Leg 2 — silence on the negative fence",
        "",
        f"{leg2['flagged']} flags over {leg2['pairs']} directed pairs (EN plurals, RU genitive, "
        "DE adjective inflection, Cyrillic/Latin homoglyphs). 170 of the original census's 203 "
        "in-entity suffix pairs were legitimate folding: an instrument that fires on them "
        "manufactures its own alarm.",
        "",
    ]

    leg3 = legs["leg3_gate"]
    lines += [
        "## Leg 3 — the verdict function's response to a missing / unknown stamp",
        "",
        "⚠ **Read what this leg is** (Fable review l2-a6-round1, F4). The pre-2026-08-07 "
        "`guards: None` labels are an AUTHOR RECONSTRUCTION, not a ledger read: in that era the "
        "stamp did not exist, so no row carried the key — and neither does any other pre-stamp "
        "ledger, guarded or not. Corpus A, the GUARDED corpus, reads "
        '`{"<missing>": 16651}` under this very function (leg 4). So this leg shows the '
        "verdict function responding to a missing/unknown stamp and to the labels it is handed; "
        "it does NOT show the deployed check separating an unguarded resolver from a "
        "guarded-but-unstamped one, and no ledger read can. That is why the epoch row exists.",
        "",
        "The construct-validity **(d)** evidence for the GATE is the stamp MECHANISM — the "
        "three audit-ref builders (D-IMPL-191: a non-model mechanism, no prompt) — plus the "
        "AST closure test (`bind_paths_in_source`) and the mutation run in the lane report §6.",
        "",
        f"* **known-worse** (pre-2026-08-07: `pre_accept_veto` reachable only from "
        f"`decide_with_llm`) — verdict **{leg3['known_worse']['verdict']}**, "
        f"{leg3['known_worse']['undispositioned_binds']:,} of "
        f"{leg3['known_worse']['binds']:,} binds undispositioned "
        f"({leg3['known_worse']['share']:.0%}), naming "
        + ", ".join(f"`{p}`" for p in leg3["known_worse"]["named_pairs"]),
        f"* **known-better** (today's measured distribution) — verdict "
        f"**{leg3['known_better']['verdict']}**, {leg3['known_better']['binds']:,} binds, "
        f"0 undispositioned",
        "",
        "The collision count moved across the SAME change (40 hits -> 0), but only because the "
        "fix removed its own numerator — which is not a quality separation. That asymmetry is "
        "why the count is report-only.",
        "",
    ]

    leg4 = legs.get("leg4_baseline")
    lines += ["## Leg 4 — pre-reset baseline of corpus A (comparator, not a demonstration)", ""]
    if not leg4:
        lines += ["_Skipped (`--skip-live`)._", ""]
    elif "error" in leg4:
        lines += [f"_Live read FAILED: {leg4['error']}_", ""]
    else:
        payload = leg4["payload"]
        residual = payload.get("guard_residual") or {}
        collisions = payload.get("form_collisions") or {}
        fan_in = payload.get("fan_in") or {}
        rev = payload.get("reversals") or {}
        lines += [
            f"Read {leg4['read_started_utc']} -> {leg4['read_finished_utc']} against "
            f"`{leg4['database']}` ({leg4['audit_log_rows']:,} audit rows).",
            "",
            "| aperture | reading |",
            "|---|---|",
            f"| epoch | {payload.get('epoch') or _NO_EPOCH} |",
            f"| guard residual | {_bracket(residual)}{residual.get('hits')} / "
            f"{residual.get('binds')} binds |",
            f"| form-collision candidates | {collisions.get('hits')} entities of "
            f"{collisions.get('entities_scanned')} scanned |",
            f"| fan-in groups | {_bracket(fan_in)}{fan_in.get('groups')} groups over "
            f"{fan_in.get('entities')} entities |",
            "| veto firings / eligible | "
            + "; ".join(
                f"{r['action'].split('.')[-1]} {r['firings']}/{r['eligible_binds']}"
                + ("*" if r.get("denominator_incomplete") else "")
                for r in (payload.get("veto_firings") or {}).get("rows", [])
            )
            + " |",
            "| reversals | "
            + (
                "UNKNOWN — no adjudicated population"
                if not rev.get("adjudicated_population")
                else ", ".join(f"{k}={v}" for k, v in (rev.get("by_action") or {}).items())
                + f"; entity_merge {rev.get('entity_merge_reversed')} refused of "
                f"{rev.get('entity_merge_decided')} decided"
            )
            + " |",
            "",
            "⚠ Every count above is a LOWER BOUND wherever an aperture reports `truncated`.",
            "",
            "⚠ `*` on a veto denominator = INCOMPLETE. Corpus A's bind rows all predate the "
            "`guards`/`decision_path` stamp, so an arm whose rows carry no `decision_path` "
            "(path A, 2a) contributes 0 to its own denominator while its veto rows still "
            "count. After the reset every bind row is stamped and this clears — which is "
            "exactly what ruling (a) (build BEFORE the reset) bought.",
            "",
            "⚠ Corpus A has NO `resolver.census_epoch` row, so COVERAGE MEASURES NOTHING here "
            "(`post_epoch_binds: null`, `note: no epoch row — unmeasured`) and the other "
            "apertures above are taken over the WHOLE ledger, which the payload labels as "
            "such (`coverage.whole_ledger`, kept only to give aperture D its denominators). "
            "Until review F4/F5 that fallback ran the verdict over every bind row ever "
            "written and reported `16,651 post-epoch binds — no guards key` one line under "
            '"coverage reads UNKNOWN". The epoch is written at deploy; the post-reset '
            "corpus is the first one with a real post-epoch window.",
            "",
        ]

    lines += [
        "## What none of this measures",
        "",
    ]
    lines += [f"* {item}" for item in census.NOT_MEASURED]
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True, help="Output directory.")
    ap.add_argument("--skip-live", action="store_true", help="Legs 1-3 only (no DB read).")
    args = ap.parse_args(argv)

    sys.path.insert(0, str(Path(__file__).resolve().parent))

    legs: dict[str, Any] = {
        "leg1_recall": leg1_recall(),
        "leg2_fence": leg2_fence(),
        "leg3_gate": leg3_known_worse_vs_better(),
    }
    if not args.skip_live:
        try:
            legs["leg4_baseline"] = leg4_live_baseline()
        except Exception as exc:  # noqa: BLE001 — a failed comparator is a REPORTED state
            legs["leg4_baseline"] = {"error": f"{type(exc).__name__}: {exc}"}

    result = {
        "generated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": _git_sha(),
        "census_version": census.CENSUS_VERSION,
        "legs": legs,
        "demonstration_pass": all(
            legs[k].get("pass") for k in ("leg1_recall", "leg2_fence", "leg3_gate")
        ),
    }

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "demo.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    (args.out / "demo.md").write_text(_markdown(result), encoding="utf-8")
    baseline = legs.get("leg4_baseline")
    if baseline and "error" not in baseline:
        (args.out / "baseline-corpusA.json").write_text(
            json.dumps({"commit": result["commit"], **baseline}, indent=2, default=str),
            encoding="utf-8",
        )

    for key in ("leg1_recall", "leg2_fence", "leg3_gate"):
        print(f"{key:<14} {'PASS' if legs[key].get('pass') else 'FAIL'}  {legs[key]['target']}")
    print(
        f"wrote {args.out}/demo.json, demo.md"
        + (", baseline-corpusA.json" if baseline and "error" not in baseline else "")
    )
    return 0 if result["demonstration_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
