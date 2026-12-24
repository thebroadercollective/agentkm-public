"""E6 Tier 1 — the over-collapse regression check (Task 5, design §2.3's "other half").

**What this is guarding.** Entity over-collapse was a real, measured defect: ``part_no`` — a
regex that also matches ordinary domain vocabulary (``COVID-19``, ``SHA-1``, ``AES-128``) —
was the mechanism behind 100 % of the ≥7-surface collapses (one entity, 262 surfaces). The
fixes were D-IMPL-114's binding allowlist (only ``gost``/``iso``/``ieee`` may hard-bind),
D-IMPL-197(a)(1)'s surface-scoping (an identifier in a QUOTE is evidence about the quote, not
about the identity of the surface), and OI-156's year veto. Those guards are code and they
still run — but they are guards over MODEL OUTPUT, and a new model emits different surfaces.
"A fixed defect staying fixed, verified, not assumed": this check re-runs the guards against
the candidate's own emissions and reports the shape for the scorecard to diff against the
incumbent's.

**No endpoint, no DB.** It reads the claims this arm already produced — ``scope/raw.jsonl``
(Task 3), ``gfail/raw.jsonl`` (Task 5) and ``tier2/realcorpus-claims.jsonl`` when Task 7 has
written one — so it costs zero serving time and can be re-run after any scoring fix. Rows are
read DEFENSIVELY: those files are written by three different lanes and carry header rows,
error rows and non-extract row kinds, so anything without a ``claims`` list is skipped rather
than assumed.

**It is a DELTA report, not a gate.** A raw count of ``part_no`` surfaces means nothing on its
own — it depends entirely on the corpus. What means something is the same count moving between
two arms over the same inputs, which is why every number here is a plain count and the
comparison belongs to the scorecard. Two standing FLAGS are structural rather than
corpus-dependent: a harvested kind outside :data:`km.claims.hardid.HARD_BINDING_KINDS` names an
identifier family that must never reach the guard-free bind arm, and a binding id that LOST its
surface's year token to an em-dash (``truncated_binding_ids``) is an over-collapse waiting to
happen — two editions of one standard reduced to one token.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

from model_validator.arms import ArmMissing, load_arm, stamp
from model_validator.common import (
    DEFAULT_WINDOW,
    WINDOWS,
    RunPaths,
    read_jsonl,
    write_json,
)

__all__ = ["SOURCES", "TIER", "collect_claims", "register", "run_collapse", "score_collapse"]

LOG = logging.getLogger("model_validator.collapse")

TIER = "collapse"

#: Every raw file this arm may have produced that carries claims, in read order.
SOURCES = ("scope/raw.jsonl", "gfail/raw.jsonl", "tier2/realcorpus-claims.jsonl")

MAX_EXAMPLES = 20

#: MINOR-4 — the year token, replicated from `km.claims.decide._YEAR_RE` (decide.py:382)
#: CHARACTER FOR CHARACTER: a year in [1800, 2099] bounded by non-digits. The public helper
#: `decide.year_tokens` uses this exact pattern and is what the veto itself reads, so the
#: grouping key here must not be looser: the old ``\b\d{4}\b`` also stripped 4-digit runs that
#: are not years ("3000 kg", "0100"), grouping surfaces the veto would never have compared and
#: reporting the difference as year-veto work. `test_year_regex_is_the_production_one` pins the
#: two against each other so a change in production cannot drift silently past this file.
_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")

#: MINOR-5 — the dash-truncation GOST class, reported as a FLAG. OI-284 (L6, session 75) fixed
#: hardid to accept a typographic dash plus a SINGLE optional space before a year-shaped tail
#: ("ГОСТ Р 34.12— 2015" and "ГОСТ Р 34.12—2015" both now bind their year). What still
#: truncates post-L6: (a) an ordinary sentence dash with a space on BOTH sides
#: ("ГОСТ Р 34.12 — 2015" — deliberately never treated as an edition separator, since that
#: would swallow real prose dashes everywhere), and (b) any dash code point hardid's
#: `_PATTERNS` does not itself recognize (U+2010–U+2012, U+2015, U+2212 — hardid accepts only
#: ASCII hyphen, en-dash U+2013, and em-dash U+2014). Both classes stay live detectors: this
#: file's `truncated_binding_ids` and the OI-284 census's `year_not_in_binding_id`.
_TRUNCATING_DASH_YEAR_RE = re.compile(r"\S\s*[‐‑‒—―−]\s*((?<!\d)(?:1[89]\d{2}|20\d{2})(?!\d))")


# --------------------------------------------------------------------------- collection


def collect_claims(paths: RunPaths) -> tuple[list[dict], dict[str, int]]:
    """Every claim this arm emitted, plus ``{source: n_claims}``.

    Defensive by design: a missing file is not an error (the lane that writes it may not have
    run), and a row without a list-valued ``claims`` key is skipped — header rows, error rows
    and any future row kind pass through harmlessly.
    """
    claims: list[dict] = []
    sources: dict[str, int] = {}
    for rel in SOURCES:
        path = paths.arm_dir / rel
        if not path.exists():
            continue
        found = 0
        for row in read_jsonl(path):
            if not isinstance(row, dict) or row.get("error"):
                continue
            row_claims = row.get("claims")
            if not isinstance(row_claims, list):
                continue
            for claim in row_claims:
                if isinstance(claim, dict):
                    claims.append(claim)
                    found += 1
        if found:
            sources[rel] = found
    return claims, sources


# ------------------------------------------------------------------------------ scoring


def _year_veto_pairs(surfaces: list[str]) -> tuple[list[dict], dict[str, int]]:
    """Surface PAIRS that only the OI-156 year veto keeps apart.

    Two surfaces are compared only when they share a year-stripped normalized form — i.e. they
    are the same name modulo a date, which is exactly the population the veto exists for
    (``European Grand Prix`` vs ``1997 European Grand Prix``, the largest smoke false-merge
    class). Comparing all surfaces pairwise would be quadratic AND meaningless; grouping first
    keeps it bounded by the size of each same-name group.
    """
    from km.claims.decide import year_veto_reason

    groups: dict[str, list[str]] = {}
    for surface in sorted(set(surfaces)):
        key = " ".join(_strip_years(surface).split()).casefold()
        if key:
            groups.setdefault(key, []).append(surface)

    hits: list[dict] = []
    by_reason: dict[str, int] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        for i, left in enumerate(members):
            for right in members[i + 1 :]:
                reason = year_veto_reason(left, [right])
                if reason is None:
                    continue
                by_reason[reason] = by_reason.get(reason, 0) + 1
                hits.append({"surfaces": sorted([left, right]), "reason": reason})
    return hits, by_reason


def _strip_years(surface: str) -> str:
    return _YEAR_RE.sub(" ", surface)


def _truncated_year_suffix(surface: str, binding_value: str) -> str | None:
    """The year a binding id DROPPED because an em-dash cut its match short, or ``None``.

    Fires only when all three hold, so an ordinary dated surface ("ГОСТ 1234-88 от 1990 года")
    does not: the surface carries a year attached by a dash the harvester cannot consume
    (:data:`_TRUNCATING_DASH_YEAR_RE`), that year is NOT in the binding value, and the binding
    value is a prefix of the surface up to the dash — i.e. the match really did stop there.
    """
    normalized = " ".join(binding_value.split()).casefold()
    for match in _TRUNCATING_DASH_YEAR_RE.finditer(surface):
        year = match.group(1)
        if year in binding_value:
            continue
        # The harvested value is the surface text up to the dash, modulo normalize_identifier
        # (whitespace collapse + en-dash fold + upper-case), so compare case/space-folded.
        head = " ".join(surface[: match.start(1)].split()).casefold()
        if head.rstrip(" ‐‑‒—―−-").endswith(normalized.rstrip(" -")):
            return year
    return None


def score_collapse(claims: list[dict]) -> dict:
    """The over-collapse shape of a set of claims. Pure: no model, no DB, no files."""
    from km.claims.hardid import (
        HARD_BINDING_KINDS,
        SURFACE_ONLY_KINDS,
        harvest_binding_identifiers,
        harvest_identifiers,
    )

    surfaces: list[str] = []
    by_kind: dict[str, int] = {}
    surface_only: dict[str, int] = {}
    binding_values: list[tuple[str, str]] = []
    surfaces_with_binding: set[str] = set()
    truncated_binding_ids: list[dict] = []
    examples: list[dict] = []

    for claim in claims:
        surface = str(claim.get("entity_surface") or "").strip()
        if not surface:
            continue
        surfaces.append(surface)
        # SURFACE-scoped on purpose (D-IMPL-197(a)(1)): the quote is passed as "" so an
        # identifier cited in evidence can never be stamped onto this surface's identity.
        harvested = harvest_identifiers(surface, "")
        for kind, values in harvested.items():
            by_kind[kind] = by_kind.get(kind, 0) + len(values)
            if kind in SURFACE_ONLY_KINDS:
                surface_only[kind] = surface_only.get(kind, 0) + len(values)
        binding = harvest_binding_identifiers(surface)
        if binding:
            surfaces_with_binding.add(surface)
        for kind, values in binding.items():
            for value in values:
                binding_values.append((kind, value))
                if len(examples) < MAX_EXAMPLES:
                    examples.append({"surface": surface, "kind": kind, "value": value})
                truncated = _truncated_year_suffix(surface, value)
                if truncated is not None:
                    truncated_binding_ids.append(
                        {
                            "surface": surface,
                            "kind": kind,
                            "value": value,
                            "dropped_year": truncated,
                        }
                    )
        if harvested and not binding and len(examples) < MAX_EXAMPLES:
            examples.append(
                {
                    "surface": surface,
                    "kind": sorted(harvested)[0],
                    "value": harvested[sorted(harvested)[0]][0],
                    "binding": False,
                }
            )

    veto_hits, veto_by_reason = _year_veto_pairs(surfaces)
    flagged = sorted(k for k in by_kind if k not in HARD_BINDING_KINDS)

    return {
        "tier": TIER,
        "n_claims": len(claims),
        "surfaces": len(set(surfaces)),
        "surface_emissions": len(surfaces),
        # MINOR-6: this is an EMISSION count (one per harvested value per claim surface), not
        # a count of identifiers or of surfaces — the old name `binding_ids` read as both.
        "binding_id_emissions": len(binding_values),
        "distinct_binding_ids": len(set(binding_values)),
        "surfaces_with_binding_id": len(surfaces_with_binding),
        # MINOR-5 FLAG (report only). A binding id whose surface carries a year the id lost to
        # an em-dash: two editions of one standard then bind to the same token. Counted here so
        # the scorecard SEES the class; the harvester itself is not touched by this lane.
        "truncated_binding_ids": len(truncated_binding_ids),
        "truncated_binding_id_examples": truncated_binding_ids[:MAX_EXAMPLES],
        "truncated_binding_id_note": (
            "FLAG, not a failure: since OI-284 (L6), hardid accepts a typographic dash plus a "
            "SINGLE optional space before a year (both '...— 2015' and '...—2015' bind their "
            "year). What still truncates: an ordinary sentence dash spaced on BOTH sides "
            "('...34.12 — 2015') and dash code points outside hardid's ASCII/en-dash/em-dash "
            "set. Reported for the scorecard."
        ),
        "by_kind": dict(sorted(by_kind.items())),
        "surface_only_kinds_seen": dict(sorted(surface_only.items())),
        # A kind outside HARD_BINDING_KINDS is a FLAG, not a failure: it is queryable
        # metadata by design and must never take the guard-free arm-1 shortcut.
        "flagged_kinds": flagged,
        "hard_binding_kinds": sorted(HARD_BINDING_KINDS),
        "year_veto_hits": len(veto_hits),
        "year_veto_by_reason": dict(sorted(veto_by_reason.items())),
        "examples": (veto_hits + examples)[:MAX_EXAMPLES],
        "delta_note": (
            "counts are corpus-dependent and mean nothing alone — the scorecard reads them as "
            "a DELTA against the incumbent's same-inputs run. No bar is gated on them."
        ),
        "guards": "D-IMPL-114 binding allowlist + D-IMPL-197(a)(1) surface scope + OI-156 year veto",
    }


# ------------------------------------------------------------------------------- runner


def run_collapse(paths: RunPaths) -> dict:
    """Score this arm's emitted claims and write ``collapse/scored.json``.

    Raises `ArmMissing` when this window/arm was never registered (N-2a → CLI exit 3).
    """
    load_arm(paths)
    claims, sources = collect_claims(paths)
    body = score_collapse(claims)
    body["sources"] = sources
    if not sources:
        body["note"] = (
            "no raw claims found for this arm — run the scope and/or gfail probes first "
            f"(looked for {list(SOURCES)} under {paths.arm_dir})"
        )
    stamp(paths, body)
    write_json(paths.tier(TIER) / "scored.json", body)
    return body


# ---------------------------------------------------------------------------------- CLI


def _cmd_collapse(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    try:
        body = run_collapse(paths)
    except ArmMissing as exc:
        print(f"collapse: {exc}", file=sys.stderr)
        raise SystemExit(3) from exc
    print(
        f"collapse: claims={body['n_claims']} surfaces={body['surfaces']} "
        f"binding_id_emissions={body['binding_id_emissions']} "
        f"(distinct {body['distinct_binding_ids']}, "
        f"surfaces {body['surfaces_with_binding_id']}) "
        f"year_veto_hits={body['year_veto_hits']}"
    )
    if body["flagged_kinds"]:
        print(f"  FLAG non-binding kinds harvested: {body['flagged_kinds']}")
    if body["truncated_binding_ids"]:
        print(
            f"  FLAG binding id shorter than its surface's year token (em-dash truncation): "
            f"{body['truncated_binding_ids']}"
        )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(TIER, help="tier 1: over-collapse regression check (no endpoint)")
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.set_defaults(func=_cmd_collapse)
