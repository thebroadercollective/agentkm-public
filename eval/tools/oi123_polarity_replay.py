"""OI-123 / OI-169 — the R1 demonstration legs (a) and (b). Report-only, read-only.

Two legs, one report, no writes anywhere:

**leg (a) — frozen replay** over the E6 window-1 INCUMBENT polarity probe's ``raw.jsonl``
(``eval/reports/session-69/e6/w1-ingestion/incumbent/polarity/``). It re-scores that arm's own
emissions with :func:`km.claims.polarity_norm.normalize` applied and reports the
``double_encoding_rate`` before and after, per item. **DIRECTIONAL only**: n = 34 labels over
22 items, and the numerator's predicate (``scope_vote.has_neg_token``) is the same list the
normaliser is built from, so a rate computed this way measures list overlap, not accuracy
(plan §6, ``[B2]``). It is reported per item so a reader can see WHICH claims moved.

**leg (b) — live bounded census** over the working ``km`` database (the corpus it holds NOW —
the docstring said "corpus A", which the 2026-09-08 reset dissolved). Read-only,
index-backed (``claims_doc_idx``), ``LIMIT``-bounded, ``statement_timeout``-ed per OI-201: the
document list is read once (``ORDER BY doc_id LIMIT``, a pkey walk), then each document's claims
are pulled by its own index with a per-document ``ORDER BY claim_id LIMIT`` — a small bounded
sort inside one document, which is what makes the LIMIT deterministic (round-1 review m6: the
tool used to claim "nothing is sorted server-side", which was false). Everything else is
aggregated in Python by :func:`aggregate_claims`, a PURE function the tests drive over
in-memory rows; no ``GROUP BY``/``DISTINCT`` and no ``vector`` column is ever touched.

What leg (b) reports:

* leading vs interior share of token-carrying ``negates``;
* R1 strips and refusals by reason and by ``value_type``;
* the **bound-direction delta — REPORT-ONLY since the round-1 review (M3)**: the signature
  ``bounds._bounds_in_display_units`` reads out of ``value_raw`` before and after the decision.
  Its reader and the ``comparator`` refusal are the SAME marker list by reference, so no strip
  can ever move it: the 0 is construction, not measurement (D-IMPL-246 (a)). The same is now
  true of the independent ``lexical_comparator`` lexicon, which the census reports beside it —
  adding a second reader that the refusal also consults does not buy a measurement either, and
  the honest statement is that **this lane has no gated direction bar**. Its GATED evidence is
  the labelled precision sample, whose strata now include every refusal class;
* the **round-1 shadow**: how many rows round 1 would have STRIPPED that round 2 refuses
  (``idiom``, ``lexical_comparator``, ``date``, ``punctuation``) — the size of the known-worse
  class the review found;
* **both fold fractions, COMPUTED AND NEVER APPLIED** — R1+F's (``affirms`` rows with a leading
  token, the write-time re-encode candidates) and R1+FLIP's (``scope_vote.eff_polarity`` over
  every token-carrying ``negates`` row, split text / boolean-agreeing / boolean-disagreeing over
  the same-span both-polarity groups). These are decision 3b's inputs; this tool implements
  neither route;
* the **n ≥ 100 precision sample** for the Fable labelling round, drawn deterministically from
  EIGHT strata — both members of the double-encoded groups, the strips, one stratum per refusal
  hazard (``interior``, ``comparator``, ``lexical_comparator``, ``idiom``), random ``negates``,
  and the ``affirms``-with-leading-token rows gate (3) needs. Since the round-2 interior fold
  each hazard stratum holds LEADING-token rows only, so it grades a strip that could have been
  wrong rather than a row R1 would never have touched.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/oi123_polarity_replay.py --out-dir eval/reports/session-75/oi123 frozen \
        --raw eval/reports/session-69/e6/w1-ingestion/incumbent/polarity/raw.jsonl
    python eval/tools/oi123_polarity_replay.py --out-dir eval/reports/session-75/oi123 census

``--out-dir`` is a PRE-subcommand option (review round 3, m3: the old runlines put it after the
subcommand and exited 2); ``test_every_documented_runline_parses`` re-parses whatever is written
here through the real parser.

Outputs (under ``--out-dir``): ``replay.json`` (both legs, keyed ``leg_a`` / ``leg_b``),
``replay.md`` (re-rendered from the json after either leg), ``precision-sample.jsonl``.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.claims import bounds, polarity_norm
from km.claims.scope_vote import eff_polarity, has_neg_token

#: The frozen leg-(a) input, by path. Named so the report can state what it replayed.
DEFAULT_RAW = Path("eval/reports/session-69/e6/w1-ingestion/incumbent/polarity/raw.jsonl")

#: Reproducibility: the sample draw and the random-``negates`` stratum are seeded.
DEFAULT_SEED = 20260907

#: OI-201 bounds for every live statement.
STATEMENT_TIMEOUT = "10s"
WORK_MEM = "16MB"


# --------------------------------------------------------------------------- shared scoring


def _direction(value_raw: str | None, unit: object) -> str | None:
    """The bound DIRECTION ``value_raw`` reads out, as a signature.

    ``bounds._bounds_in_display_units`` is the parser the contradiction engine's envelope
    derivation calls; it is private, and this tool reaches for it deliberately rather than
    re-implementing the direction rules, because a second implementation is exactly how a
    "delta 0" bar becomes a measurement of the tool instead of the code.
    """
    if not value_raw:
        return None
    try:
        parsed = bounds._bounds_in_display_units(value_raw, unit)
    except Exception:  # a census must not crash on one malformed row
        return "error"
    if parsed is None:
        return None
    lo, hi = parsed
    return f"{'lo' if lo is not None else '-'}/{'hi' if hi is not None else '-'}"


def _decide(claim: dict) -> polarity_norm.PolarityNormDecision:
    # Review r1 LOW-3 (Farsi FA-B4): live resolve passes the claim language, so must the replay —
    # an fa negates row is refused as `fa_negation` there, never stripped.
    return polarity_norm.normalize(
        claim.get("value_type"),
        claim.get("polarity"),
        claim.get("value_raw"),
        language=claim.get("language"),
    )


def _unit(value_norm: object) -> object:
    return value_norm.get("unit") if isinstance(value_norm, dict) else None


def _value_part(value_norm: object) -> str | None:
    """``identity.norm_key``'s value part for boolean/enum/identifier (``:342-343``)."""
    return None if value_norm is None else str(value_norm).casefold()


# --------------------------------------------------------------------------- leg (a)


def leg_a(raw_path: Path) -> dict:
    """Frozen replay over one arm's ``raw.jsonl``. Pure over the file; no DB, no model."""
    header: dict = {}
    inputs: dict = {}
    per_item: dict[str, dict] = {}
    totals = {
        "n_claims": 0,
        "n_negates": 0,
        "double_encoded_before": 0,
        "double_encoded_after": 0,
        "stripped": 0,
        "refused": 0,
        "unchanged": 0,
    }
    refusals: Counter[str] = Counter()
    changed: list[dict] = []

    for line in raw_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        kind = row.get("kind")
        if kind == "header":
            header = row
            continue
        if kind == "inputs":
            inputs = row
            continue
        if kind != "extract" or row.get("error"):
            continue
        for claim in row.get("claims") or []:
            item_id = str(claim.get("_item_id") or "")
            item = per_item.setdefault(
                item_id,
                {
                    "item_id": item_id,
                    "n_claims": 0,
                    "n_negates": 0,
                    "double_encoded_before": 0,
                    "double_encoded_after": 0,
                    "stripped": 0,
                },
            )
            item["n_claims"] += 1
            totals["n_claims"] += 1

            decision = _decide(claim)
            if decision.action == "refused":
                refusals[decision.reason] += 1
            totals[
                {"stripped": "stripped", "refused": "refused"}.get(decision.action, "unchanged")
            ] += 1

            if str(claim.get("polarity") or "") != "negates":
                continue
            item["n_negates"] += 1
            totals["n_negates"] += 1
            raw = claim.get("value_raw")
            before = bool(has_neg_token(raw if isinstance(raw, str) else None))
            after_raw = decision.value_raw if decision.stripped else raw
            after = bool(has_neg_token(after_raw if isinstance(after_raw, str) else None))
            item["double_encoded_before"] += int(before)
            item["double_encoded_after"] += int(after)
            totals["double_encoded_before"] += int(before)
            totals["double_encoded_after"] += int(after)
            if decision.stripped:
                item["stripped"] += 1
                changed.append(
                    {
                        "item_id": item_id,
                        "claim_id": claim.get("claim_id"),
                        "value_type": claim.get("value_type"),
                        "quote": claim.get("quote"),
                        "value_raw_before": raw,
                        "value_raw_after": decision.value_raw,
                        "token": decision.token,
                        "direction_before": _direction(raw, _unit(claim.get("value_norm"))),
                        "direction_after": _direction(
                            decision.value_raw, _unit(claim.get("value_norm"))
                        ),
                    }
                )

    def rate(num: int, den: int) -> float | None:
        return None if den <= 0 else num / den

    bound_delta = sum(1 for c in changed if c["direction_before"] != c["direction_after"])
    return {
        "leg": "a-frozen-replay",
        "input": str(raw_path),
        "arm": header.get("probe"),
        "started_utc": header.get("utc"),
        "n_items_sent": inputs.get("n_items_sent"),
        "n_labelled_items": inputs.get("n_labelled_items"),
        "n_labels": inputs.get("n_labels"),
        "totals": totals,
        "refusals_by_reason": dict(sorted(refusals.items())),
        "double_encoding_rate_before": rate(totals["double_encoded_before"], totals["n_negates"]),
        "double_encoding_rate_after": rate(totals["double_encoded_after"], totals["n_negates"]),
        "bound_direction_delta": bound_delta,
        "per_item": [per_item[k] for k in sorted(per_item)],
        "changed_claims": changed,
        "report_only": (
            "The rate's predicate is scope_vote.has_neg_token, the same list the normaliser is "
            "built from: this measures list overlap, not accuracy. n = 22 items / 34 labels — "
            "DIRECTIONAL. The lane's only GATED evidence is the labelled precision sample "
            "(leg b): the bound-direction delta was demoted to REPORT-ONLY by the round-1 "
            "review (M3) because its reader and the comparator refusal are one marker list."
        ),
        "utc": datetime.now(UTC).isoformat(),
    }


# --------------------------------------------------------------------------- leg (b)


_CLAIM_COLUMNS = (
    "claim_id, doc_id, chunk_id, char_start, char_end, quote, entity_surface, "
    "attribute_surface, value_type, value_raw, value_norm, modality::text AS modality, "
    "polarity, language"
)


def _fetch_documents(conn, text_, limit: int) -> list[Any]:
    rows = conn.execute(
        text_("SELECT doc_id FROM km.documents ORDER BY doc_id LIMIT :lim"),
        {"lim": limit},
    ).fetchall()
    return [r[0] for r in rows]


def _fetch_claims(conn, text_, doc_id, per_doc_limit: int) -> list[dict]:
    rows = conn.execute(
        text_(
            f"SELECT {_CLAIM_COLUMNS} FROM km.claims "  # noqa: S608 - fixed column list
            "WHERE doc_id = :doc AND superseded_by IS NULL "
            "ORDER BY claim_id LIMIT :lim"
        ),
        {"doc": doc_id, "lim": per_doc_limit},
    ).mappings()
    return [dict(r) for r in rows]


def _group_key(claim: dict) -> tuple:
    """The same-span identity OI-169's double-encoded pair shares (the ``claim_id`` recipe
    minus ``value_raw``, ``polarity`` and the scope)."""
    return (
        str(claim["chunk_id"]),
        claim["char_start"],
        claim["char_end"],
        claim["entity_surface"],
        claim["attribute_surface"],
        claim["modality"],
    )


def _folded_identity_part(claim: dict) -> str | None:
    """W8-3 lane Z (OI-302): the VALUE part of a claim's identity key AFTER the polarity fold.

    ``norm_key`` keys ``boolean``/``enum``/``identifier`` on the model's own
    ``str(value_norm).casefold()`` and returns ``None`` for ``text``
    (``src/km/claims/identity.py:338-343``), while the fold acts on the POLARITY column. So
    two same-span members unify iff this part matches: the polarity difference is folded
    away, the value part is not. A group whose members yield >= 2 distinct parts is NOT
    unified by any polarity fold — the OI-302 population, and the draw rule of the
    ``not_unified_twin`` stratum.
    """
    vt = str(claim.get("value_type") or "")
    if vt in ("boolean", "enum", "identifier"):
        part = _value_part(claim.get("value_norm"))
        return None if part is None else str(part).casefold()
    return None


def _round1_strip_candidate(claim: dict) -> bool:
    """Would ROUND 1 of this module have stripped this row?

    Round 1's rule, written out once: a ``negates`` row with a token, no ``bounds.py``
    comparator, a LEADING match, ``value_type != "quantity"`` and a non-empty remainder. The
    census subtracts it from today's decision to size the known-worse class the review found
    (idiom / lexical comparator / date / punctuation-headed). It is a SHADOW of superseded
    behaviour and is never applied to anything.
    """
    raw = claim.get("value_raw")
    if str(claim.get("polarity") or "") != "negates" or not isinstance(raw, str) or not raw:
        return False
    if not polarity_norm.has_token(raw) or polarity_norm.has_comparator(raw):
        return False
    match = polarity_norm.leading_match(raw)
    if match is None or str(claim.get("value_type")) == "quantity":
        return False
    return bool(raw[match.end() :].lstrip())


def aggregate_claims(batches: Iterable[list[dict]]) -> dict:
    """PURE per-document aggregation — the whole of leg (b) minus the database.

    ``batches`` yields one list of claim mappings per document. Factored out of the DB loop so
    the census has tests over in-memory rows (round-1 review m6: ``leg_b`` had none).
    """
    totals: Counter[str] = Counter()
    by_value_type: dict[str, Counter] = defaultdict(Counter)
    refusals: Counter[str] = Counter()
    bound_moves: list[dict] = []
    docs_read = 0

    pool_group_rows: list[dict] = []
    pool_negates: list[dict] = []
    pool_affirms_leading: list[dict] = []
    # W8-3 lane Z (OI-302): the same-span groups the fold does NOT unify. The existing
    # ``pool_group_rows`` takes both members of EVERY group with no unified/not-unified
    # split, so it cannot serve this row. Additive: nothing above is changed.
    pool_not_unified_twin: list[dict] = []
    # W8-3 lane Z: the three sitting classes ENUMERATED by claim_id. The sample draw shares
    # one ``seen`` set, so a small class can be consumed by an earlier stratum (OI-304's is a
    # strict SUBSET of the lexical-comparator refusal and always is). The enumeration is how
    # the sitting reads a class in full regardless of what the draw happened to label.
    class_not_unified: list[str] = []
    class_empty_result: list[str] = []
    class_correlative: list[str] = []

    fold: Counter[str] = Counter()
    groups_seen = 0
    groups_both_polarity = 0
    groups_with_token = 0
    groups_leading = 0

    for claims in batches:
        docs_read += 1
        groups: dict[tuple, list[dict]] = defaultdict(list)

        for claim in claims:
            totals["n_claims"] += 1
            vt = str(claim["value_type"])
            raw = claim["value_raw"]
            polarity = str(claim["polarity"])
            by_value_type[vt]["n"] += 1
            groups[_group_key(claim)].append(claim)

            token_anywhere = polarity_norm.has_token(raw)
            leading = polarity_norm.leading_match(raw) is not None

            if polarity == "negates":
                totals["n_negates"] += 1
                by_value_type[vt]["negates"] += 1
                if token_anywhere:
                    totals["negates_with_token"] += 1
                    by_value_type[vt]["negates_with_token"] += 1
                    totals["negates_leading" if leading else "negates_interior"] += 1
                    fold["flip_candidates"] += 1
                    fold[f"flip_{vt}"] += 1
                    # the fold's own predicate, recomputed rather than assumed
                    if eff_polarity(polarity, raw) != "affirms":
                        fold["flip_predicate_disagreement"] += 1
                if len(pool_negates) < 5000:
                    pool_negates.append(claim)
            else:
                totals["n_affirms"] += 1
                if leading:
                    totals["affirms_leading_token"] += 1
                    by_value_type[vt]["affirms_leading_token"] += 1
                    if (
                        not polarity_norm.has_comparator(raw)
                        and vt not in polarity_norm.IDENTITY_INPUT_VALUE_TYPES
                    ):
                        fold["reencode_candidates"] += 1
                        fold[f"reencode_{vt}"] += 1
                        if len(pool_affirms_leading) < 2000:
                            pool_affirms_leading.append(claim)

            decision = _decide(claim)
            totals[f"r1_{decision.action}"] += 1
            # W8-3 lane Z (OI-303 / OI-304), report-side enumeration
            if decision.action == "refused":
                if decision.reason == "empty_result":
                    class_empty_result.append(str(claim["claim_id"]))
                if polarity_norm.has_correlative_comparative(claim.get("value_raw")):
                    class_correlative.append(str(claim["claim_id"]))
            by_value_type[vt][f"r1_{decision.action}"] += 1
            if decision.action == "refused":
                refusals[decision.reason] += 1
                by_value_type[vt][f"refused_{decision.reason}"] += 1
                # the round-1 shadow: rows the superseded rule stripped and this one refuses
                if _round1_strip_candidate(claim):
                    totals["round1_would_have_stripped_now_refused"] += 1
                    totals[f"round1_shadow_{decision.reason}"] += 1
            if decision.stripped:
                unit = _unit(claim["value_norm"])
                before = _direction(raw, unit)
                after = _direction(decision.value_raw, unit)
                if before != after:
                    totals["bound_direction_delta"] += 1
                    if len(bound_moves) < 50:
                        bound_moves.append(
                            {
                                "claim_id": claim["claim_id"],
                                "value_raw_before": raw,
                                "value_raw_after": decision.value_raw,
                                "direction_before": before,
                                "direction_after": after,
                            }
                        )
                if polarity_norm.has_lexical_comparator(decision.value_raw):
                    # cannot happen while the refusal reads this lexicon; counted anyway so a
                    # future relaxation of the refusal shows up instead of hiding
                    totals["lexical_comparator_survived_a_strip"] += 1

        for members in groups.values():
            groups_seen += 1
            polarities = {str(c["polarity"]) for c in members}
            if len(polarities) < 2:
                continue
            groups_both_polarity += 1
            neg = [c for c in members if str(c["polarity"]) == "negates"]
            aff = [c for c in members if str(c["polarity"]) == "affirms"]
            if not any(polarity_norm.has_token(c["value_raw"]) for c in neg):
                continue
            groups_with_token += 1
            if any(polarity_norm.leading_match(c["value_raw"]) is not None for c in neg):
                groups_leading += 1
            vt = str(neg[0]["value_type"])
            if vt == "text":
                fold["group_text_unified"] += 1
            elif vt in ("boolean", "enum", "identifier"):
                parts_neg = {_value_part(c["value_norm"]) for c in neg}
                parts_aff = {_value_part(c["value_norm"]) for c in aff}
                if parts_neg & parts_aff:
                    fold["group_boolean_agreeing"] += 1
                else:
                    fold["group_boolean_disagreeing"] += 1
            else:
                fold[f"group_{vt}"] += 1
            if len(pool_group_rows) < 2000:
                pool_group_rows.extend(members)
            # W8-3 lane Z (OI-302), additive and AFTER the existing append so no existing
            # pool changes: >= 2 distinct folded identity parts => no polarity fold can
            # unify this group.
            if len({_folded_identity_part(c) for c in members}) >= 2:
                fold["group_not_unified_by_fold"] += 1
                class_not_unified.extend(str(c["claim_id"]) for c in members)
                if len(pool_not_unified_twin) < 2000:
                    pool_not_unified_twin.extend(members)

    return {
        "docs_read": docs_read,
        "totals": totals,
        "by_value_type": by_value_type,
        "refusals": refusals,
        "bound_moves": bound_moves,
        "fold": fold,
        "groups": {
            "same_span_groups": groups_seen,
            "both_polarity": groups_both_polarity,
            "both_polarity_with_token": groups_with_token,
            "both_polarity_leading": groups_leading,
        },
        "pools": {
            "group_rows": pool_group_rows,
            "negates": pool_negates,
            "affirms_leading": pool_affirms_leading,
            # W8-3 lane Z (OI-302), additive
            "not_unified_twin": pool_not_unified_twin,
        },
        # W8-3 lane Z: the three sitting classes, in full, by claim_id (report-side).
        # The sample draw shares one ``seen`` set, so a small class can be consumed by an
        # earlier stratum -- OI-304's is a strict SUBSET of the lexical-comparator refusal
        # and always is. This enumeration is how the sitting reads each class in full.
        "sitting_classes": {
            "oi302_not_unified_twin_members": class_not_unified,
            "oi303_empty_result_refusals": class_empty_result,
            "oi304_correlative_refusals": class_correlative,
        },
    }


def leg_b(
    dsn: str,
    *,
    doc_limit: int,
    per_doc_limit: int,
    max_claims: int,
    sample_n: int,
    seed: int,
    sample_path: Path,
) -> dict:
    from sqlalchemy import create_engine
    from sqlalchemy import text as sa_text

    from km.common.db import _to_sqlalchemy_url

    engine = create_engine(
        _to_sqlalchemy_url(dsn),
        connect_args={"options": "-csearch_path=km,public"},
        pool_size=1,
        max_overflow=0,
        future=True,
    )

    seen_claims = 0

    def _batches():
        nonlocal seen_claims
        with engine.connect() as conn:
            conn.execute(sa_text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
            conn.execute(sa_text(f"SET LOCAL work_mem = '{WORK_MEM}'"))
            for doc_id in _fetch_documents(conn, sa_text, doc_limit):
                if seen_claims >= max_claims:
                    return
                conn.execute(sa_text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
                claims = _fetch_claims(conn, sa_text, doc_id, per_doc_limit)
                seen_claims += len(claims)
                yield claims

    agg = aggregate_claims(_batches())
    engine.dispose()

    totals = agg["totals"]
    refusals = agg["refusals"]
    fold = agg["fold"]
    pools = agg["pools"]

    sample = _draw_sample(
        pools["group_rows"],
        pools["negates"],
        pools["affirms_leading"],
        sample_n=sample_n,
        seed=seed,
        not_unified_twin=pools.get("not_unified_twin"),
    )
    _write_sample(sample_path, sample)

    def rate(num: int, den: int) -> float | None:
        return None if den <= 0 else num / den

    return {
        "leg": "b-live-census",
        "database": dsn.rsplit("/", 1)[-1],
        "read_posture": (
            f"read-only; document list by pkey order (ORDER BY doc_id LIMIT {doc_limit}); claims "
            f"by claims_doc_idx with a per-document ORDER BY claim_id LIMIT {per_doc_limit}; "
            f"SET LOCAL statement_timeout={STATEMENT_TIMEOUT}, work_mem={WORK_MEM}; no "
            "server-side GROUP BY/DISTINCT, no vector column touched (OI-201)"
        ),
        "docs_read": agg["docs_read"],
        "totals": dict(sorted(totals.items())),
        "refusals_by_reason": dict(sorted(refusals.items())),
        "by_value_type": {
            k: dict(sorted(v.items())) for k, v in sorted(agg["by_value_type"].items())
        },
        "shares": {
            "token_carrying_share_of_negates": rate(
                totals["negates_with_token"], totals["n_negates"]
            ),
            "leading_share_of_negates": rate(totals["negates_leading"], totals["n_negates"]),
            "interior_share_of_negates": rate(totals["negates_interior"], totals["n_negates"]),
            "leading_share_of_token_carrying": rate(
                totals["negates_leading"], totals["negates_with_token"]
            ),
        },
        "groups": agg["groups"],
        "round1_shadow": {
            "would_have_stripped_now_refused": totals["round1_would_have_stripped_now_refused"],
            "by_reason": {
                k.removeprefix("round1_shadow_"): v
                for k, v in sorted(totals.items())
                if k.startswith("round1_shadow_")
            },
            "note": (
                "Rows the SUPERSEDED round-1 rule stripped and this rule refuses — the size of "
                "the known-worse class the round-1 review found (M1/M2/M3/m1). Shadow only."
            ),
        },
        "fold_fractions_computed_never_applied": {
            "counts": dict(sorted(fold.items())),
            "r1_plus_f_reencode_fraction_of_claims": rate(
                fold["reencode_candidates"], totals["n_claims"]
            ),
            "r1_plus_f_reencode_fraction_of_affirms": rate(
                fold["reencode_candidates"], totals["n_affirms"]
            ),
            "r1_plus_flip_fold_fraction_of_claims": rate(
                fold["flip_candidates"], totals["n_claims"]
            ),
            "r1_plus_flip_fold_fraction_of_negates": rate(
                fold["flip_candidates"], totals["n_negates"]
            ),
            "note": (
                "COMPUTED, NEVER APPLIED. R1+F re-keys on a RE-resolve (polarity is a norm_key "
                "and text-key component); R1+FLIP re-keys the three compare-time keys on a "
                "RE-resolve and nothing on a fresh mint. Neither route is built — decision 3b."
            ),
        },
        "bound_direction_delta": totals["bound_direction_delta"],
        "bound_direction_moves": agg["bound_moves"],
        "bound_direction_is_report_only": (
            "REPORT-ONLY (round-1 review M3): the reader (bounds._bounds_in_display_units) and "
            "the comparator refusal share ONE marker list by reference, so a strip cannot move "
            "this number — the 0 is construction, not measurement (D-IMPL-246 (a)). The same "
            "holds for the independent lexical lexicon once the refusal reads it. This lane "
            "has NO gated direction bar; its gated evidence is the labelled precision sample."
        ),
        "lexical_comparator_survived_a_strip": totals["lexical_comparator_survived_a_strip"],
        # W8-3 lane Z: the three sitting classes in full, by claim_id -- read the class
        # from HERE, not from the sample's labels (the draw shares one ``seen`` set and a
        # small class can be consumed by an earlier stratum; OI-304's always is).
        "sitting_classes": {
            k: {"n": len(v), "claim_ids": v} for k, v in agg["sitting_classes"].items()
        },
        "precision_sample": {
            "path": str(sample_path),
            "n": len(sample),
            "seed": seed,
            "strata": dict(Counter(r["stratum"] for r in sample)),
        },
        "utc": datetime.now(UTC).isoformat(),
    }


def _sample_row(claim: dict, stratum: str) -> dict:
    decision = _decide(claim)
    return {
        "stratum": stratum,
        "claim_id": claim["claim_id"],
        "doc_id": str(claim["doc_id"]),
        "chunk_id": str(claim["chunk_id"]),
        "char_start": claim["char_start"],
        "char_end": claim["char_end"],
        "quote": claim["quote"],
        "entity_surface": claim["entity_surface"],
        "attribute_surface": claim["attribute_surface"],
        "value_type": claim["value_type"],
        "value_raw": claim["value_raw"],
        "value_norm": claim["value_norm"],
        "modality": claim["modality"],
        "polarity": claim["polarity"],
        "language": claim["language"],
        "r1_action": decision.action,
        "r1_reason": decision.reason,
        "r1_value_raw_after": decision.value_raw,
        "r1_token": decision.token,
        # blank label fields for the Fable round — one file in, one file out
        "label_is_double_encoded": None,
        "label_strip_correct": None,
        "label_reading": None,
        "label_notes": None,
    }


def _draw_sample(
    group_rows: list[dict],
    negates: list[dict],
    affirms_leading: list[dict],
    *,
    sample_n: int,
    seed: int,
    not_unified_twin: list[dict] | None = None,
) -> list[dict]:
    """Eight strata, deterministic. The sample is the lane's GATED evidence, so it must be
    reproducible from the seed and must contain the known-worse cases beside the known-better
    ones — a sample of strips only would grade the normaliser on the rows it already agrees
    with.

    **Round-2 review M1 (ii).** The hazard strata are drawn BY REFUSAL REASON, and until the
    interior fold the two direction rules were anywhere-matchers: 11/15 `lexical_comparator`
    rows and 12/15 `comparator` rows carried no leading token, so the labeller would have
    graded rows on which no strip is possible. With `interior` decided first
    (`polarity_norm.normalize`), every reason but `interior` implies a leading match — the
    hazard strata now hold exactly the rows a strip could have got wrong, and the interior
    shape keeps its own separate stratum (D-IMPL-246 (d))."""
    rng = random.Random(seed)
    out: list[dict] = []
    seen: set[str] = set()

    def take(rows: list[dict], stratum: str, k: int) -> None:
        """Fill this stratum's QUOTA. ``sample_n`` is a floor on the whole draw, never a cap on
        a stratum: capping would starve the last stratum drawn, and the last stratum is the
        ``affirms``-with-leading-token one gate (3) is entirely about."""
        pool = sorted(rows, key=lambda c: c["claim_id"])
        rng.shuffle(pool)
        for claim in pool:
            if k <= 0:
                return
            if claim["claim_id"] in seen:
                continue
            seen.add(claim["claim_id"])
            out.append(_sample_row(claim, stratum))
            k -= 1

    n_groups = max(1, sample_n // 2)
    take(group_rows, "double_encoded_group", n_groups)

    # Every REFUSAL class gets its own stratum (round-1 review M1/M3): the human round has to
    # be able to grade the refusals, not only the strips. `negates_comparator` is drawn by the
    # bounds marker list — the instrument under test — so `negates_lexical_comparator` is drawn
    # by the INDEPENDENT lexicon instead, and both are labelled.
    by_reason: dict[str, list[dict]] = {}
    stripped: list[dict] = []
    for claim in negates:
        decision = _decide(claim)
        if decision.stripped:
            stripped.append(claim)
        elif decision.action == "refused":
            by_reason.setdefault(decision.reason, []).append(claim)

    quota = max(1, sample_n // 8)
    take(stripped, "negates_stripped", quota)
    take(by_reason.get("interior", []), "negates_interior", quota)
    take(by_reason.get("comparator", []), "negates_comparator", quota)
    take(by_reason.get("lexical_comparator", []), "negates_lexical_comparator", quota)
    take(by_reason.get("idiom", []), "negates_idiom", quota)
    take(negates, "negates_random", quota)
    take(affirms_leading, "affirms_leading_token", quota)

    # ----------------------------------------------------------------- W8-3 lane Z (Q9)
    # THREE additive strata, drawn AFTER every existing one, from the SAME seeded ``rng``
    # and through the SAME ``take`` and its shared ``seen`` set. Because ``take`` only
    # READS ``seen`` for rows an earlier stratum already took, every existing stratum's
    # draw is byte-identical to the base — pinned by
    # ``tests/unit/eval_tools/test_oi123_strata_pin.py``.
    #
    # Why each is needed (the existing eight cannot serve them):
    #   * ``not_unified_twin`` (OI-302): ``double_encoded_group`` draws both members of
    #     EVERY same-span group with no unified/not-unified split.
    #   * ``negates_empty_result`` (OI-303): the refusal strata are interior / comparator /
    #     lexical_comparator / idiom — there is no ``empty_result`` stratum at all.
    #   * ``negates_correlative`` (OI-304): the correlative predicate folds into the
    #     ``lexical_comparator`` refusal (``polarity_norm.py:490``), so the class is not
    #     identifiable by reason and is drawn by calling the predicate DIRECTLY.
    take(not_unified_twin or [], "not_unified_twin", quota)
    take(by_reason.get("empty_result", []), "negates_empty_result", quota)
    correlative = [
        c
        for c in negates
        if _decide(c).action == "refused"
        and polarity_norm.has_correlative_comparative(c.get("value_raw"))
    ]
    take(correlative, "negates_correlative", quota)
    return out


def _write_sample(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


# --------------------------------------------------------------------------- rendering


def _fmt(value: object) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def render_md(doc: dict) -> str:
    lines: list[str] = [
        "# OI-123 / OI-169 — R1 demonstration legs (a) and (b)",
        "",
        "**Report-only unless a line says GATED.** No route is built: the hook, the lever, the",
        "fold branch and the schema variant all wait on owner decision 3b. Nothing here writes.",
        "",
    ]
    a = doc.get("leg_a")
    if a:
        t = a["totals"]
        lines += [
            "## Leg (a) — frozen replay (E6 w1 incumbent)",
            "",
            f"Input: `{a['input']}` (arm `{a.get('arm')}`, started {a.get('started_utc')}).",
            f"Pack: {a.get('n_items_sent')} items sent, {a.get('n_labelled_items')} labelled, "
            f"{a.get('n_labels')} labels — **DIRECTIONAL**.",
            "",
            "| metric | value |",
            "|---|---|",
            f"| claims replayed | {t['n_claims']} |",
            f"| `negates` claims | {t['n_negates']} |",
            f"| double-encoded before | {t['double_encoded_before']} |",
            f"| double-encoded after R1 | {t['double_encoded_after']} |",
            f"| `double_encoding_rate` before (report-only) | "
            f"{_fmt(a['double_encoding_rate_before'])} |",
            f"| `double_encoding_rate` after (report-only) | "
            f"{_fmt(a['double_encoding_rate_after'])} |",
            f"| R1 stripped / refused / unchanged | {t['stripped']} / {t['refused']} / "
            f"{t['unchanged']} |",
            f"| refusals by reason | {a['refusals_by_reason'] or '—'} |",
            f"| bound-direction delta (**REPORT-ONLY** — reader and refusal share one marker "
            f"list) | {a['bound_direction_delta']} |",
            "",
            f"> {a['report_only']}",
            "",
            "### Per item",
            "",
            "| item | claims | negates | double-encoded before | after | stripped |",
            "|---|---|---|---|---|---|",
        ]
        for item in a["per_item"]:
            lines.append(
                f"| {item['item_id']} | {item['n_claims']} | {item['n_negates']} | "
                f"{item['double_encoded_before']} | {item['double_encoded_after']} | "
                f"{item['stripped']} |"
            )
        lines += ["", "### Every claim R1 changed", ""]
        if not a["changed_claims"]:
            lines.append("_None._")
        else:
            lines += [
                "| item | value_type | before | after | token | direction before → after |",
                "|---|---|---|---|---|---|",
            ]
            for c in a["changed_claims"]:
                lines.append(
                    f"| {c['item_id']} | {c['value_type']} | `{c['value_raw_before']}` | "
                    f"`{c['value_raw_after']}` | `{c['token']}` | "
                    f"{_fmt(c['direction_before'])} → {_fmt(c['direction_after'])} |"
                )
        lines.append("")

    b = doc.get("leg_b")
    if b:
        t = b["totals"]
        s = b["shares"]
        g = b["groups"]
        f = b["fold_fractions_computed_never_applied"]
        shadow = b.get("round1_shadow") or {
            "would_have_stripped_now_refused": "—",
            "by_reason": {},
            "note": "(leg re-run pending)",
        }
        lines += [
            # W8-3 lane Z: the heading named "corpus A" unconditionally. Corpus A was DISSOLVED
            # by the 2026-09-08 reset, so on any later run the template told a reader of
            # `replay.md` alone that a current census was history. The database it actually
            # read is the honest label.
            f"## Leg (b) — live bounded census ({doc['leg_b'].get('database', 'the working database')})",
            "",
            f"Database `{b['database']}`, {b['docs_read']} documents. Posture: {b['read_posture']}.",
            "",
            "| metric | value |",
            "|---|---|",
            f"| claims censused | {t.get('n_claims', 0)} |",
            f"| `negates` / `affirms` | {t.get('n_negates', 0)} / {t.get('n_affirms', 0)} |",
            f"| token-carrying `negates` | {t.get('negates_with_token', 0)} "
            f"({_fmt(s['token_carrying_share_of_negates'])} of `negates`) |",
            f"| leading-token `negates` | {t.get('negates_leading', 0)} "
            f"({_fmt(s['leading_share_of_negates'])} of `negates`) |",
            f"| interior-token `negates` | {t.get('negates_interior', 0)} "
            f"({_fmt(s['interior_share_of_negates'])} of `negates`) |",
            f"| R1 strips | {t.get('r1_stripped', 0)} |",
            f"| R1 refusals | {t.get('r1_refused', 0)} — {b['refusals_by_reason'] or '—'} |",
            f"| bound-direction delta (**REPORT-ONLY**, see the note) | "
            f"{b['bound_direction_delta']} |",
            f"| lexical comparator surviving a strip (report-only) | "
            f"{b.get('lexical_comparator_survived_a_strip', 0)} |",
            f"| round-1 would-have-stripped, now refused | "
            f"{shadow['would_have_stripped_now_refused']} — "
            f"{shadow['by_reason'] or '—'} |",
            f"| same-span groups / both-polarity / with token / leading | "
            f"{g['same_span_groups']} / {g['both_polarity']} / "
            f"{g['both_polarity_with_token']} / {g['both_polarity_leading']} |",
            "",
            f"> {b.get('bound_direction_is_report_only', '')}",
            "",
            f"> {shadow['note']}",
            "",
            "### Fold fractions — COMPUTED, NEVER APPLIED (decision 3b's input)",
            "",
            "| fraction | value |",
            "|---|---|",
            f"| R1+F re-encode candidates (`affirms` + leading token, non-comparator, "
            f"non-quantity) | {f['counts'].get('reencode_candidates', 0)} "
            f"({_fmt(f['r1_plus_f_reencode_fraction_of_affirms'])} of `affirms`) |",
            f"| R1+FLIP fold candidates (`eff_polarity` over token-carrying `negates`) | "
            f"{f['counts'].get('flip_candidates', 0)} "
            f"({_fmt(f['r1_plus_flip_fold_fraction_of_negates'])} of `negates`) |",
            f"| double-encoded groups: text (unified) | "
            f"{f['counts'].get('group_text_unified', 0)} |",
            f"| double-encoded groups: boolean/enum/identifier AGREEING (unified) | "
            f"{f['counts'].get('group_boolean_agreeing', 0)} |",
            f"| double-encoded groups: boolean/enum/identifier DISAGREEING (NOT unified) | "
            f"{f['counts'].get('group_boolean_disagreeing', 0)} |",
            "",
            f"> {f['note']}",
            "",
            "### By `value_type`",
            "",
            "| value_type | n | negates | with token | R1 stripped | R1 refused |",
            "|---|---|---|---|---|---|",
        ]
        for vt, counts in b["by_value_type"].items():
            lines.append(
                f"| {vt} | {counts.get('n', 0)} | {counts.get('negates', 0)} | "
                f"{counts.get('negates_with_token', 0)} | {counts.get('r1_stripped', 0)} | "
                f"{counts.get('r1_refused', 0)} |"
            )
        ps = b["precision_sample"]
        lines += [
            "",
            "### Precision sample (for the Fable labelling round)",
            "",
            f"`{ps['path']}` — n = {ps['n']}, seed {ps['seed']}, strata {ps['strata']}.",
            "",
        ]
    lines += ["", f"_Generated {datetime.now(UTC).isoformat()} by `oi123_polarity_replay.py`._", ""]
    return "\n".join(lines)


def _load(out_dir: Path) -> dict:
    path = out_dir / "replay.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _save(out_dir: Path, doc: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "replay.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    (out_dir / "replay.md").write_text(render_md(doc), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    """The CLI parser, built apart from :func:`main` so the documented runlines can be
    re-parsed by a test (review round 3, m3)."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir", type=Path, default=Path("eval/reports/session-75/oi123"), help="report root"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_a = sub.add_parser("frozen", help="leg (a): frozen replay over an arm's raw.jsonl")
    p_a.add_argument("--raw", type=Path, default=DEFAULT_RAW)

    p_b = sub.add_parser("census", help="leg (b): live bounded census (read-only)")
    p_b.add_argument("--dsn", default=None, help="default: $KM_DATABASE_URL")
    p_b.add_argument("--doc-limit", type=int, default=5000)
    p_b.add_argument("--per-doc-limit", type=int, default=20000)
    p_b.add_argument("--max-claims", type=int, default=400000)
    p_b.add_argument("--sample-n", type=int, default=120)
    p_b.add_argument("--seed", type=int, default=DEFAULT_SEED)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_dir: Path = args.out_dir
    doc = _load(out_dir)

    if args.cmd == "frozen":
        doc["leg_a"] = leg_a(args.raw)
    else:
        import os

        dsn = args.dsn or os.environ.get("KM_DATABASE_URL")
        if not dsn:
            print("KM_DATABASE_URL is not set and --dsn was not given", file=sys.stderr)
            return 2
        doc["leg_b"] = leg_b(
            dsn,
            doc_limit=args.doc_limit,
            per_doc_limit=args.per_doc_limit,
            max_claims=args.max_claims,
            sample_n=args.sample_n,
            seed=args.seed,
            sample_path=out_dir / "precision-sample.jsonl",
        )
    _save(out_dir, doc)
    print(json.dumps({k: v.get("leg") for k, v in doc.items()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
