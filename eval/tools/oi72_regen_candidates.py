"""OI-172 — regenerate the OI-72 attribute-merge candidate lists, SCREENED and provenanced.

The session-22 lists (`eval/reports/session-22/oi72-candidates-*.txt`) are raw generator
output: no header, no legend, no threshold, no SQL, no timestamp — and, worse, they put
FALSE MERGES AT THE TOP. `объём стока за 30 дней (вероятность 0,1%)` scores **1.000**
against `... (вероятность 1,0%)` because a decimal-comma digit swap costs zero trigrams.
An operator working top-down through that list merges two different design-flood
probabilities on row 153. Invariant 4 tunes false-merge to ≈ 0.

This driver re-runs BOTH discovery arms READ-ONLY, screens every row through the pure
`km.claims.attribute_merge` vetoes (OI-172), and writes:

  <out-dir>/inlanguage.txt    the trigram arm, tiered SURVIVOR / REVIEW-CAREFULLY / VETOED
  <out-dir>/crosslingual.txt  the dictionary arm (translation-only rows; the trigram rows
                              that `--cross-lingual` also prints are byte-identical to
                              inlanguage.txt and are NOT duplicated here)
  <out-dir>/candidates.json   the same content, machine-readable, reasons and all

plus a TRAP CHECKLIST section verifying that every merge trap enumerated in the OI-172
registry row lands in VETOED. The checklist FAILS LOUD (non-zero exit) if a known trap
survives the screen or vanishes from the generator output — a screen that silently stops
catching its own regression suite is the OI-29 silent-degradation class.

HUMAN VERDICTS SURVIVE REGENERATION. `<out-dir>/hand-vet-overrides.tsv`
(`a1<TAB>a2<TAB>verdict<TAB>reason`) carries the hand-vet result into every artifact: rows
gain a `HAND-VET:` line in the .txt files, a `hand_vet` field in the JSON, and a HAND-VET
EXCEPTIONS block at the top of each list. An override may only make a row STRICTER, and one
naming a pair the generator no longer emits is a hard failure — otherwise a regeneration
would quietly ship a list whose human review had drifted off the corpus.

TRUNCATION IS A FAILURE, NOT A DEFAULT. `--limit` defaults to 500 and the driver exits 1 if a
result set exactly fills it. The runbook's `--limit 200` silently dropped three merge traps
sitting at ranks 201-203 of a 203-row population.

Nothing is merged and nothing is written to the database: both finders are SELECT-only and
the connection is opened `postgresql_readonly=True`.

Usage (the runbook §2.2/§2.3 parameters are the defaults):

    python eval/tools/oi72_regen_candidates.py \
        --out-dir eval/reports/session-24/oi72-vetted
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from km.claims.attribute_merge import (  # noqa: E402, I001
    _TWINS_SQL,
    SCREEN_REASON_LEGEND,
    TRANSLATION_SIDE_SIMILARITY,
    _attribute_translations_path,
    _load_attribute_translations,
    _translation_twins_sql,
    find_attribute_twins,
    find_attribute_twins_by_translation,
    split_annotated_rows,
)

TIERS = ("SURVIVOR", "REVIEW-CAREFULLY", "VETOED")

# --------------------------------------------------------------------------------------
# The OI-172 trap inventory, verbatim from the registry row. Each entry is an UNORDERED
# name pair: the generator's winner/loser column assignment must not affect the check.
# `arm` says which list the trap is expected in.
# --------------------------------------------------------------------------------------
OI172_TRAPS: list[dict] = [
    # --- the two similarity-1.000 digit swaps (the headline traps)
    {
        "id": "runoff-30d-0.1-vs-1.0",
        "arm": "inlanguage",
        "names": (
            "объём стока за 30 дней (вероятность 0,1%)",
            "объём стока за 30 дней (вероятность 1,0%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "discharge-1.0-vs-0.1",
        "arm": "inlanguage",
        "names": (
            "расчётный максимальный расход воды (вероятность 1,0%)",
            "расчётный максимальный расход воды (вероятность 0,1%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    # --- rest of the exceedance-probability family
    {
        "id": "discharge-5.0-vs-0.1",
        "arm": "inlanguage",
        "names": (
            "расчётный максимальный расход воды (вероятность 5,0%)",
            "расчётный максимальный расход воды (вероятность 0,1%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "discharge-5.0-vs-1.0",
        "arm": "inlanguage",
        "names": (
            "расчётный максимальный расход воды (вероятность 5,0%)",
            "расчётный максимальный расход воды (вероятность 1,0%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "runoff-30d-0.01-vs-1.0",
        "arm": "inlanguage",
        "names": (
            "объём стока за 30 дней (вероятность 0,01%)",
            "объём стока за 30 дней (вероятность 1,0%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "runoff-30d-0.01-vs-0.1",
        "arm": "inlanguage",
        "names": (
            "объём стока за 30 дней (вероятность 0,01%)",
            "объём стока за 30 дней (вероятность 0,1%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    # The three runoff 5,0% rows sit at generator ranks 201-203 and were INVISIBLE at the
    # runbook's `--limit 200`. They are why this driver defaults to 500 and refuses to emit a
    # list that fills its own limit (review finding 2).
    {
        "id": "runoff-30d-5.0-vs-1.0",
        "arm": "inlanguage",
        "names": (
            "объём стока за 30 дней (вероятность 5,0%)",
            "объём стока за 30 дней (вероятность 1,0%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "runoff-30d-5.0-vs-0.01",
        "arm": "inlanguage",
        "names": (
            "объём стока за 30 дней (вероятность 5,0%)",
            "объём стока за 30 дней (вероятность 0,01%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "runoff-30d-5.0-vs-0.1",
        "arm": "inlanguage",
        "names": (
            "объём стока за 30 дней (вероятность 5,0%)",
            "объём стока за 30 дней (вероятность 0,1%)",
        ),
        "expect": "numeric_token_mismatch",
    },
    # --- four 1990 <-> 1991 World Sportscar Championship pairs
    {
        "id": "wsc-1990-1991-drivers-position",
        "arm": "inlanguage",
        "names": (
            "1990 World Sportscar Championship Drivers' Championship position",
            "1991 World Sportscar Championship Drivers' Championship position",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "wsc-1990-1991-podiums",
        "arm": "inlanguage",
        "names": (
            "1990 World Sportscar Championship podiums",
            "1991 World Sportscar Championship podiums",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "wsc-1990-1991-points",
        "arm": "inlanguage",
        "names": (
            "1990 World Sportscar Championship Points",
            "1991 World Sportscar Championship Points",
        ),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "wsc-1990-1991-races",
        "arm": "inlanguage",
        "names": (
            "1990 World Sportscar Championship races",
            "1991 World Sportscar Championship races",
        ),
        "expect": "numeric_token_mismatch",
    },
    # --- dose-schedule fragments
    {
        "id": "dose1-vs-dose2-interval-after-dose1",
        "arm": "inlanguage",
        "names": ("interval after Dose 1", "Dose 2 interval after Dose 1"),
        "expect": "numeric_token_mismatch",
    },
    {
        "id": "dose2-vs-dose2-interval-after-dose1",
        "arm": "inlanguage",
        "names": ("interval after Dose 2", "Dose 2 interval after Dose 1"),
        "expect": "numeric_token_mismatch",
    },
    # --- designator traps the numeric veto is structurally blind to
    {
        "id": "class-c-vs-class-b",
        "arm": "inlanguage",
        "names": ("class c network bits", "class b network bits"),
        "expect": "designator_token_mismatch",
    },
    {
        "id": "scale-level-X-vs-I",
        "arm": "inlanguage",
        "names": (
            "Scale level X Peak ground acceleration",
            "Scale level I Peak ground acceleration",
        ),
        "expect": "designator_token_mismatch",
    },
    # --- cross-lingual value_type mismatches
    {
        "id": "manufacturer-identifier-vs-text",
        "arm": "crosslingual",
        "names": ("manufacturer", "производитель"),
        "expect": "value_type_mismatch",
    },
    {
        "id": "founding-text-vs-date",
        "arm": "crosslingual",
        "names": ("founding", "дата основания"),
        "expect": "value_type_mismatch",
    },
    {
        "id": "location_type-enum-vs-text",
        "arm": "crosslingual",
        "names": ("location_type", "расположение"),
        "expect": "value_type_mismatch",
    },
]


#: What the OI-172 registry row CLAIMS about the trap population vs what the generator
#: actually emits at full population. The divergence is real and is flagged, not papered
#: over — see `_trap_block`. (Correcting open-items.md is the orchestrator's job.)
REGISTRY_VS_EMITTED = {
    "numeric-differing pairs": (14, 15),
    "World Sportscar Championship pairs": (6, 4),
}

#: Hand-vet verdicts an operator may attach to a candidate pair. Ordered by severity; a
#: hand-vet may only make a row MORE restrictive than the machine screen, never less — a
#: human override must not be able to unblock a merge trap by accident.
HAND_VET_VERDICTS = ("MERGE-SAFE", "SUSPICIOUS", "VETO-RECOMMENDED")
HAND_VET_TIER = {
    "MERGE-SAFE": "SURVIVOR",
    "SUSPICIOUS": "REVIEW-CAREFULLY",
    "VETO-RECOMMENDED": "VETOED",
}
_TIER_SEVERITY = {"SURVIVOR": 0, "REVIEW-CAREFULLY": 1, "VETOED": 2}

OVERRIDES_FILENAME = "hand-vet-overrides.tsv"


def load_hand_vet_overrides(path: Path) -> dict[frozenset, dict]:
    """Parse the hand-vet override TSV: ``a1<TAB>a2<TAB>verdict<TAB>reason``.

    Keyed by the UNORDERED uuid pair, so a winner/loser flip in the generator cannot silently
    detach a human verdict from its row. Fail-loud on shape errors: a dropped override is a
    dropped merge-trap warning."""
    if not path.exists():
        return {}
    out: dict[frozenset, dict] = {}
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 4:
            raise ValueError(
                f"{path.name}:{lineno}: expected 4 tab-separated fields, got {len(parts)}"
            )
        a1, a2, verdict, reason = (p.strip() for p in parts)
        if verdict not in HAND_VET_VERDICTS:
            raise ValueError(f"{path.name}:{lineno}: unknown verdict {verdict!r}")
        if not (a1 and a2 and reason):
            raise ValueError(f"{path.name}:{lineno}: empty field")
        key = frozenset((a1, a2))
        if key in out:
            raise ValueError(f"{path.name}:{lineno}: duplicate override for {a1} / {a2}")
        out[key] = {"verdict": verdict, "reason": reason, "a1": a1, "a2": a2}
    return out


def apply_hand_vet(rows: list[dict], overrides: dict[frozenset, dict]) -> list[frozenset]:
    """Attach hand-vet verdicts to ``rows`` IN PLACE and re-tier where the human is stricter
    than the machine. Returns the keys of overrides that matched nothing — the caller fails
    on those, because an override pointing at a row the generator no longer emits means the
    hand-vet has silently gone stale against the corpus."""
    seen: set[frozenset] = set()
    for row in rows:
        key = frozenset((str(row["a1"]), str(row["a2"])))
        ov = overrides.get(key)
        if ov is None:
            continue
        seen.add(key)
        row["hand_vet"] = ov["verdict"]
        row["hand_vet_reason"] = ov["reason"]
        row["screen_tier"] = row["tier"]
        wanted = HAND_VET_TIER[ov["verdict"]]
        if _TIER_SEVERITY[wanted] > _TIER_SEVERITY[row["tier"]]:
            row["tier"] = wanted
    return [k for k in overrides if k not in seen]


# --------------------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------------------
def _indent(text: str, prefix: str = "    ") -> str:
    return "\n".join(prefix + line if line else line for line in text.strip().splitlines())


def _wrap(text: str, *, first: str, rest: str, width: int = 96) -> str:
    import textwrap

    return textwrap.fill(text, width=width, initial_indent=first, subsequent_indent=rest)


def format_row(row: dict) -> list[str]:
    """One candidate as its headline line plus any veto / review evidence lines."""
    vt = row.get("value_type")
    loser_vt = row.get("value_type_loser")
    if loser_vt is not None and loser_vt != vt:
        vt = f"{vt}!={loser_vt}"
    seed = ""
    if row.get("seed_en"):
        seed = f"  [seed: {row['seed_ru']} → {row['seed_en']}]"
    lines = [
        f"{row['sim']:.3f}  shared={row['shared_entities']}  {vt}  "
        f"{row['name1']} ({row['a1']})  <->  {row['name2']} ({row['a2']}){seed}"
    ]
    detail = row.get("screen_detail") or {}
    for reason in row.get("veto_reasons") or []:
        evidence = ""
        if reason == "numeric_token_mismatch":
            a, b = detail["numeric_tokens"]
            evidence = f"  numerals {a} vs {b}"
        elif reason == "value_type_mismatch":
            a, b = detail["value_types"]
            evidence = f"  value_type {a} vs {b}"
        elif reason == "designator_token_mismatch":
            a, b = detail["designator_tokens"]
            evidence = f"  designator {a!r} vs {b!r}"
        lines.append(f"       VETO  {reason}{evidence}")
    for flag in row.get("review_flags") or []:
        evidence = ""
        if flag == "qualifier_tokens_added":
            evidence = f"  extra tokens {detail.get('qualifier_tokens')}"
        elif flag == "symbol_delta":
            evidence = f"  symbols {detail.get('symbol_delta')}"
        lines.append(f"       REVIEW  {flag}{evidence}")
    if row.get("hand_vet"):
        lines.append(f"       HAND-VET: {row['hand_vet']} — {row['hand_vet_reason']}")
    return lines


def _tier_block(title: str, rows: list[dict], note: str) -> str:
    head = f"{'=' * 86}\n{title}  ({len(rows)} rows)\n{note}\n{'=' * 86}"
    if not rows:
        return f"{head}\n(none)\n"
    body = "\n".join(line for row in rows for line in format_row(row))
    return f"{head}\n{body}\n"


def check_traps(arm: str, buckets: dict[str, list[dict]]) -> list[dict]:
    """Verify each OI-172 trap for ``arm`` landed in VETOED with the expected reason."""
    results = []
    by_pair: dict[frozenset, tuple[str, dict]] = {}
    for tier, rows in buckets.items():
        for row in rows:
            by_pair[frozenset((row["name1"], row["name2"]))] = (tier, row)
    for trap in OI172_TRAPS:
        if trap["arm"] != arm:
            continue
        hit = by_pair.get(frozenset(trap["names"]))
        if hit is None:
            verdict, detail = "ABSENT", "pair not emitted by the generator on this corpus"
        else:
            tier, row = hit
            reasons = row.get("veto_reasons") or []
            if tier == "VETOED" and trap["expect"] in reasons:
                verdict, detail = "VETOED", ", ".join(reasons)
            elif tier == "VETOED":
                verdict, detail = "VETOED-OTHER-REASON", ", ".join(reasons)
            else:
                verdict, detail = f"NOT-CAUGHT ({tier})", ", ".join(reasons) or "-"
        results.append({**trap, "verdict": verdict, "detail": detail})
    return results


def _trap_block(results: list[dict], *, note_registry: bool) -> str:
    lines = [
        "=" * 86,
        f"TRAP CHECKLIST — OI-172 registry inventory  ({len(results)} traps for this arm)",
        "Every trap must read VETOED. ABSENT / NOT-CAUGHT is a driver failure (exit 1).",
        "=" * 86,
    ]
    if note_registry:
        lines.append(
            "NOTE — this inventory is the GENERATOR-VERIFIED trap set, and it does not match the"
        )
        lines.append(
            "OI-172 registry row's prose. Registry-claimed vs actually emitted at full population:"
        )
        for label, (claimed, emitted) in REGISTRY_VS_EMITTED.items():
            lines.append(f"  {label:<38} registry says {claimed}, generator emits {emitted}")
        lines.append(
            "  The registry also attributes two `вероятность 5,0%` rows to the wrong family: they"
        )
        lines.append(
            "  are `объём стока`, not `расчётный максимальный расход воды`, and they sat at ranks"
        )
        lines.append(
            "  201-203, i.e. BELOW the runbook's --limit 200. Registry erratum owed (orchestrator)."
        )
        lines.append("")
    for r in results:
        lines.append(f"  [{r['verdict']:<20}] {r['id']}")
        lines.append(f"       {r['names'][0]}  <->  {r['names'][1]}")
        lines.append(f"       expected: {r['expect']}   got: {r['detail']}")
    return "\n".join(lines) + "\n"


def render_report(
    *,
    arm: str,
    title: str,
    generated_at: str,
    params: dict,
    mechanism: str,
    sql: str,
    buckets: dict[str, list[dict]],
    traps: list[dict],
    extra_notes: list[str],
) -> str:
    total = sum(len(v) for v in buckets.values())
    param_lines = "\n".join(f"#   {k:<20} {v}" for k, v in params.items())
    legend = "\n".join(
        _wrap(text, first=f"#   {code:<26} ", rest="#" + " " * 32)
        for code, text in SCREEN_REASON_LEGEND.items()
    )
    notes = "\n".join(_wrap(n, first="#   - ", rest="#     ") for n in extra_notes)
    header = f"""\
{"#" * 86}
# {title}
{"#" * 86}
#
# PROVENANCE
#   generated-at (UTC)   {generated_at}
#   generator            eval/tools/oi72_regen_candidates.py (OI-172)
#   discovery function   {mechanism}
#   database             km (READ-ONLY: postgresql_readonly=True; both arms are SELECT-only)
#   supersedes           eval/reports/session-22/oi72-candidates-*.txt (unscreened, no header)
#   runbook              docs/runbooks/attribute-merge.md §2.2/§2.3
#
# PARAMETERS
{param_lines}
#
# HOW TO READ A ROW
#   <sim>  shared=<N>  <value_type>  <winner name> (<winner uuid>)  <->  <loser name> (<uuid>)
#     sim        similarity of the two canonical_names in [0,1]. For the trigram arm this is
#                pg_trgm similarity(); for the dictionary arm it is the WEAKER of the two
#                per-side matches (1.000 = both sides matched the dictionary exactly).
#                sim is a SURFACE score. It is not evidence of sameness — the two 1.000 rows
#                that started OI-172 were different flood probabilities.
#     shared=N   the two attributes already co-occur on N entities via non-superseded,
#                non-advisory claims. N=1 is the WEAKEST evidence tier and is the majority of
#                this list — one shared entity is one coincidence, not a pattern.
#     winner     left column = proposed winner (kept); right = proposed loser (tombstoned).
#                The dictionary arm guarantees the winner is the English row structurally.
#     a!=b       value_type disagreement between winner and loser (dictionary arm only).
#
# TIERS  (the FINAL tier — machine screen, then the hand-vet, whichever is stricter)
#   SURVIVOR          passed all vetoes and the hand-vet found no reason to block it. STILL A
#                     CANDIDATE, NOT A DECISION (invariant 3: humans adjudicate).
#   REVIEW-CAREFULLY  an advisory flag fired, or a human marked it SUSPICIOUS; read the claims.
#   VETOED            a merge-trap guard fired, or a human marked it VETO-RECOMMENDED. Do NOT
#                     merge without a written justification; the row is kept (never deleted)
#                     so the reasoning stays auditable.
#
# HAND-VET
#   Rows a human reviewed carry a `HAND-VET: <verdict> — <reason>` line, sourced from
#   hand-vet-overrides.tsv (a1, a2, verdict, reason) and echoed as `hand_vet` in
#   candidates.json. A hand-vet can only make a row STRICTER than the machine screen, never
#   looser, so no override can accidentally unblock a merge trap; where it re-tiers a row, the
#   machine's own verdict is preserved as `screen_tier` in the JSON. An override naming a pair
#   the generator no longer emits is a FAILURE (exit 1), not a silent no-op — a stale hand-vet
#   is a hand-vet that has stopped protecting anything. See hand-vet-report.md for the prose.
#
# VETO / FLAG LEGEND
{legend}
#
# NOTES
{notes}
#
# COUNTS
#   total candidates     {total}
#   SURVIVOR             {len(buckets["SURVIVOR"])}
#   REVIEW-CAREFULLY     {len(buckets["REVIEW-CAREFULLY"])}
#   VETOED               {len(buckets["VETOED"])}
#   hand-vetted rows     {sum(1 for v in buckets.values() for r in v if r.get("hand_vet"))}
#
# GENERATOR SQL (verbatim; the thresholds above are its bound parameters)
{_indent(sql, "#   ")}
#
{"#" * 86}

"""
    parts = [
        header,
        _hand_vet_block(buckets),
        _trap_block(traps, note_registry=arm == "inlanguage"),
        "",
    ]
    parts.append(
        _tier_block(
            "SURVIVORS",
            buckets["SURVIVOR"],
            "Passed all vetoes and the hand-vet. Still a candidate, not a decision (invariant 3).",
        )
    )
    parts.append(
        _tier_block(
            "REVIEW-CAREFULLY",
            buckets["REVIEW-CAREFULLY"],
            "An advisory flag fired or a human marked it SUSPICIOUS — read the claims first.",
        )
    )
    parts.append(
        _tier_block(
            "VETOED",
            buckets["VETOED"],
            "A merge-trap guard fired or a human recommended against it. Kept for audit; "
            "merging one needs written justification.",
        )
    )
    return "\n".join(parts)


def _hand_vet_block(buckets: dict[str, list[dict]]) -> str:
    """The non-MERGE-SAFE human verdicts, gathered at the TOP of the file.

    Without this an operator meets a VETO-RECOMMENDED row only if they happen to read the
    line under it, 150 rows down a list sorted by a score that does not correlate with
    correctness. The rows are also re-tiered, so this block is a summary, not the only guard."""
    flagged = [
        r
        for tier in TIERS
        for r in buckets[tier]
        if r.get("hand_vet") and r["hand_vet"] != "MERGE-SAFE"
    ]
    lines = [
        "=" * 86,
        f"HAND-VET EXCEPTIONS — read before merging anything  ({len(flagged)} rows)",
        "Rows a human reviewed and did NOT clear. Each is also re-tiered below.",
        "=" * 86,
    ]
    if not flagged:
        lines.append("(none)")
    for r in flagged:
        lines.append(f"  [{r['hand_vet']:<16}] {r['name1']}  <->  {r['name2']}")
        lines.append(_wrap(r["hand_vet_reason"], first="       ", rest="       ", width=92))
        lines.append(
            f"       tier: screen said {r.get('screen_tier', r['tier'])} -> now {r['tier']}"
        )
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--min-similarity", type=float, default=0.9)
    ap.add_argument("--shared-entities", type=int, default=1)
    ap.add_argument("--include-text", action="store_true", default=False)
    # 500, not the runbook's 200: the true in-language population at these thresholds is 203,
    # and the three rows past 200 are ALL merge traps (`объём стока … 5,0%`). A candidate list
    # that silently ends at its own limit hides exactly the rows it exists to surface.
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument(
        "--out-dir",
        default=str(REPO_ROOT / "eval/reports/session-24/oi72-vetted"),
        help="directory for inlanguage.txt / crosslingual.txt / candidates.json",
    )
    ap.add_argument(
        "--overrides",
        default=None,
        help=f"hand-vet override TSV (default: <out-dir>/{OVERRIDES_FILENAME})",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    from sqlalchemy import text

    from km.common.db import get_engine

    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    with get_engine().connect().execution_options(postgresql_readonly=True) as conn:
        # Prove the read-only posture rather than asserting it in a comment: if the execution
        # option were ever dropped, this tool must refuse to touch `km` at all.
        ro = conn.execute(text("SHOW transaction_read_only")).scalar_one()
        if ro != "on":
            raise RuntimeError(f"refusing to run: transaction_read_only={ro!r}, expected 'on'")
        inlang = find_attribute_twins(
            conn,
            min_similarity=args.min_similarity,
            shared_entities=args.shared_entities,
            include_text=args.include_text,
            limit=args.limit,
            screen=True,
        )
        xling = find_attribute_twins_by_translation(
            conn,
            shared_entities=args.shared_entities,
            include_text=args.include_text,
            limit=args.limit,
            screen=True,
        )

    # `km attributes twins --cross-lingual` prints the union and labels each row's arm; the
    # trigram half of that union is byte-identical to the in-language list, so the
    # cross-lingual report carries the translation-only rows and says so, rather than making
    # an operator hand-vet 200 rows twice.
    inlang_keys = {frozenset((str(r["a1"]), str(r["a2"]))) for r in inlang}
    xling_only = [r for r in xling if frozenset((str(r["a1"]), str(r["a2"]))) not in inlang_keys]
    both_arms = [r for r in xling if frozenset((str(r["a1"]), str(r["a2"]))) in inlang_keys]

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # The finders already annotated every row (screen=True). Splitting must NOT re-screen:
    # the hand-vet overrides adjust `tier` in between, and re-annotating would discard them.
    def _buckets(rows: list[dict]) -> dict[str, list[dict]]:
        s, r, v = split_annotated_rows(rows)
        return {"SURVIVOR": s, "REVIEW-CAREFULLY": r, "VETOED": v}

    overrides_path = Path(args.overrides) if args.overrides else out_dir / OVERRIDES_FILENAME
    overrides = load_hand_vet_overrides(overrides_path)
    unmatched = apply_hand_vet(inlang + xling_only, overrides)
    if unmatched:
        print(
            f"\nHAND-VET OVERRIDES ARE STALE — {len(unmatched)} override(s) name a pair the "
            f"generator no longer emits ({overrides_path}):",
            file=sys.stderr,
        )
        for key in unmatched:
            ov = overrides[key]
            print(f"  {ov['a1']} / {ov['a2']}  [{ov['verdict']}]", file=sys.stderr)
        print(
            "  Re-do the hand-vet against the current corpus; do not ship a list whose human "
            "review has drifted off it.",
            file=sys.stderr,
        )
        return 1

    seed_rows = len(_load_attribute_translations())
    reports = {
        "inlanguage": {
            "title": "OI-72 attribute-merge candidates — IN-LANGUAGE (trigram) arm, VETTED",
            "rows": inlang,
            "mechanism": "km.claims.attribute_merge.find_attribute_twins (km attributes twins)",
            "sql": str(_TWINS_SQL),
            "params": {
                "min_similarity": args.min_similarity,
                "shared_entities": args.shared_entities,
                "include_text": args.include_text,
                "limit": args.limit,
            },
            "notes": [
                "This arm joins on EQUAL value_type, so the value_type veto can never fire "
                "here; it exists for the dictionary arm.",
                "This arm is structurally blind to every RU/EN pair — trigram similarity "
                "across scripts is 0. See crosslingual.txt for that arm.",
                "LIMIT is applied by the database BEFORE screening, so a veto does not "
                "promote a row from below the cut. The driver REFUSES to emit a list that "
                "fills its own limit (that would mean silent truncation); at --limit 200 the "
                "old lists dropped three merge traps sitting at ranks 201-203.",
            ],
        },
        "crosslingual": {
            "title": "OI-72 attribute-merge candidates — CROSS-LINGUAL (dictionary) arm, VETTED",
            "rows": xling_only,
            "mechanism": (
                "km.claims.attribute_merge.find_attribute_twins_by_translation "
                "(km attributes twins --cross-lingual)"
            ),
            "sql": _translation_twins_sql_skeleton(seed_rows),
            "params": {
                "shared_entities": args.shared_entities,
                "include_text": args.include_text,
                "limit": args.limit,
                "side_similarity": TRANSLATION_SIDE_SIMILARITY,
                "dictionary": _attribute_translations_path().relative_to(REPO_ROOT),
                "dictionary_rows": seed_rows,
            },
            "notes": [
                "--min-similarity does NOT apply to this arm: trigram similarity across "
                "scripts is 0, so the dictionary keys the pair and the 0.6 per-side floor "
                "only absorbs morphology within each script.",
                "The dictionary is a curated PRIOR with an unmeasured real-world hit rate, "
                "not a measurement. `[seed: ru → en]` on each row IS the evidence — read it.",
                f"{len(both_arms)} pair(s) were also reachable by the trigram arm and are "
                "reported in inlanguage.txt instead of being duplicated here.",
                "Winner is always the English row (enforced structurally by a script guard).",
            ],
        },
    }

    payload: dict = {
        "generated_at": generated_at,
        "generator": "eval/tools/oi72_regen_candidates.py",
        "database": "km (read-only)",
        "supersedes": ["eval/reports/session-22/oi72-candidates-*.txt"],
        "arms": {},
        "traps": [],
    }
    failures: list[str] = []
    truncated: list[str] = []
    for arm, spec in reports.items():
        # A result set exactly the size of its LIMIT is indistinguishable from a truncated
        # one, and the tail of this list is where the traps live. Refuse rather than guess.
        raw_count = len(inlang) if arm == "inlanguage" else len(xling)
        if raw_count >= args.limit:
            truncated.append(f"{arm}: {raw_count} rows == --limit {args.limit}")
        buckets = _buckets(spec["rows"])
        traps = check_traps(arm, buckets)
        payload["traps"].extend(traps)
        failures.extend(
            f"{arm}: {t['id']} -> {t['verdict']}" for t in traps if t["verdict"] != "VETOED"
        )
        report_text = render_report(
            arm=arm,
            title=spec["title"],
            generated_at=generated_at,
            params=spec["params"],
            mechanism=spec["mechanism"],
            sql=spec["sql"],
            buckets=buckets,
            traps=traps,
            extra_notes=spec["notes"],
        )
        path = out_dir / f"{arm}.txt"
        path.write_text(report_text, encoding="utf-8")
        hand_vetted = sum(1 for t in TIERS for r in buckets[t] if r.get("hand_vet"))
        payload["arms"][arm] = {
            "mechanism": spec["mechanism"],
            "parameters": {k: str(v) for k, v in spec["params"].items()},
            "counts": {tier: len(buckets[tier]) for tier in TIERS},
            "hand_vetted": hand_vetted,
            "rows": {tier: [_jsonable(r) for r in buckets[tier]] for tier in TIERS},
        }
        print(
            f"{arm}: {len(spec['rows'])} candidates -> "
            + ", ".join(f"{tier} {len(buckets[tier])}" for tier in TIERS)
            + f"  (hand-vetted {hand_vetted})  [{path}]"
        )

    payload["hand_vet_overrides"] = {
        "path": str(overrides_path.relative_to(REPO_ROOT))
        if overrides_path.is_relative_to(REPO_ROOT)
        else str(overrides_path),
        "count": len(overrides),
    }
    (out_dir / "candidates.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    print(f"json: {out_dir / 'candidates.json'}")

    if truncated:
        print(
            "\nLIST MAY BE TRUNCATED — a result set that exactly fills its limit is "
            "indistinguishable from a cut-off one, and the tail is where the traps live:",
            file=sys.stderr,
        )
        for t in truncated:
            print(f"  {t}", file=sys.stderr)
        print(f"  Re-run with a larger --limit (current default {args.limit}).", file=sys.stderr)
        return 1
    if failures:
        print("\nTRAP CHECKLIST FAILED — the screen did not catch:", file=sys.stderr)
        for f in failures:
            print(f"  {f}", file=sys.stderr)
        return 1
    print(f"trap checklist: all {len(payload['traps'])} OI-172 traps VETOED")
    return 0


def _translation_twins_sql_skeleton(n_pairs: int) -> str:
    """The dictionary-arm SQL with the inline VALUES seed collapsed — the real statement
    binds two parameters per dictionary row, which would bury the query."""
    sql = _translation_twins_sql(1)
    return sql.replace(
        "VALUES (:ru0, :en0)",
        f"VALUES (:ru0, :en0), ... [{n_pairs} rows bound from the dictionary file]",
    )


_JSON_SCALARS = (str, int, float, bool, list, dict, type(None))


def _jsonable(row: dict) -> dict:
    """UUIDs and Decimals stringify; everything already JSON-native passes through."""
    return {k: (v if isinstance(v, _JSON_SCALARS) else str(v)) for k, v in row.items()}


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
