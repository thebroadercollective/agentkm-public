#!/usr/bin/env python3
"""OI-207 scope-key census — the committed, deterministic reproducer for every number in
``docs/plans/session-30/oi207-natural-label-scope-analysis.md``.

READ-ONLY and OFFLINE by construction: it opens only the stored A/B driver JSONL run records
under ``eval/reports/session-28/ab/runs/`` and imports the production scope tables from
``km.claims.scope_vote``. **No database connection, no model call, no ``/etc/km/env``** — it
runs from a bare checkout with only the repo on ``sys.path``.

Why this file exists (review finding C-1): the first census was produced by throwaway ``/tmp``
scripts, and the lever blast-radius columns did not reproduce because that script re-implemented
the canonicalizer and dropped its value-stringification step (``_stringify_scope_value``), so a
scope carrying a non-string scalar read as "changed" against the real canonicalizer's output on
every lever. **Nothing here re-implements canonicalization.** The lever simulation runs the REAL
:func:`km.claims.scope_vote.canonicalize_scope` with the candidate alias table temporarily
overlaid onto the module's ``SCOPE_KEY_ALIASES`` (see :func:`alias_overlay`), so casefolding,
sorted-key iteration, ``none``-sentinel stripping, ``None``-value dropping, first-writer-wins
collisions and value stringification are all exactly production semantics.

Usage (from the repo root, venv active)::

    python eval/tools/oi207_scope_census.py --check

Options:
  --runs-root PATH   run-record root (default ``eval/reports/session-28/ab/runs``)
  --doc-key {instance,name}
                     how a "document" is counted. ``instance`` (default) = one JSONL file =
                     one ``doc_id``; ``name`` collapses the ``-<8 hex>`` doc_id suffix so the
                     two ``interim-clinical-considerations-pdf-{420da67a,bbc7024f}`` instances
                     count as ONE named document. Both are printed under ``--check``.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import json
import re
import statistics
import sys
from collections.abc import Iterator
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT / "src") not in sys.path:  # allow a bare `python eval/tools/...` invocation
    sys.path.insert(0, str(_REPO_ROOT / "src"))

import km.claims.scope_vote as scope_vote  # noqa: E402
from km.claims.scope_vote import SCOPE_KEYS, canonicalize_scope  # noqa: E402

SCOPE_KEY_SET = frozenset(SCOPE_KEYS)

A0_RUNS = ("a0-r1", "a0-r2", "a0-r3")
CONTROL_RUNS = ("a0-r1", "a1-r1", "a2-r1", "a3-r1")

_DOC_ID_SUFFIX = re.compile(r"-[0-9a-f]{8}$")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")

#: Lever L1 (A-small) — the 7 W-render natural labels, gold-verified against
#: ``eval/synthetic-run/worldspec-w2.json`` and mirroring ``eval/tools/scope_ab_score.py``'s
#: ``SLICE_W_RENDER_KEY_ALIASES`` minus ``duty`` (already in the enum — blocker B1).
LEVER_L1_ALIASES: dict[str, str] = {
    "режим": "mode",
    "груз": "cargo",
    "плечо": "leg",
    "укладка": "stow",
    "stowage": "stow",
    "power": "plug",
    "питание": "plug",
}

#: Lever L2 (A-large) — L1 + the "clean" temporal/clinical/sport/generic mappings hand-derived
#: from the §2.4 bucket classification. 73 entries. This table is a MEASUREMENT ARTEFACT, not a
#: proposal: it exists so the L2 row of the §3 blast-radius table is reproducible. Several of its
#: entries are exactly the ones §3.1/§4 flag as unresolved design questions (``race``→``event``
#: forks with ``compare.py``'s ``race``→``round``; ``*_date``→``date`` runs at the pinned
#: ``test_no_alias_collapses_date_into_the_year_family`` boundary; the category-E catch-alls
#: ``context``/``scope``/``status``/``type``→``condition`` are the mappings §3.1 argues AGAINST).
LEVER_L2_ALIASES: dict[str, str] = {
    **LEVER_L1_ALIASES,
    # B — temporal
    "start_date": "date",
    "end_date": "date",
    "as_of": "date",
    "as_of_date": "date",
    "quote_date": "date",
    "effective_date": "date",
    "contract_date": "date",
    "regulation_date": "date",
    "delivery_date": "date",
    "month": "period",
    "months": "period",
    "quarter": "period",
    "decade": "period",
    "duration": "period",
    "interval": "period",
    "horizon": "period",
    "timing": "period",
    "delivery_year": "year",
    "start_year": "year",
    "target_year": "year",
    "vaccine_year": "year",
    # C — clinical
    "age": "age_group",
    "recipient_age": "age_group",
    "population": "age_group",
    "target_group": "age_group",
    "target_population": "age_group",
    "age_transition": "age_group",
    "vaccination_status": "vaccination_history",
    "vaccine_history": "vaccination_history",
    "previous_history": "vaccination_history",
    "previous_doses": "vaccination_history",
    "prior_doses": "vaccination_history",
    "dose_sequence": "dose",
    "doses_indicated": "dose",
    "indicated_doses": "dose",
    "dose_type": "dose",
    "immune_status": "immunocompromised",
    "immunocompromised_status": "immunocompromised",
    "health_status": "condition",
    "patient_condition": "condition",
    "patient_status": "condition",
    "medical_condition": "condition",
    # D — sport/event
    "race": "event",
    "championship": "event",
    "competition": "event",
    "circuit": "location",
    "activity": "event",
    # C/F — product dimensions
    "vaccine": "model",
    "vaccine_type": "model",
    "system": "model",
    "technology": "model",
    "version": "model",
    # E — generic catch-alls (measured for completeness; §3.1 excludes them)
    "context": "condition",
    "scope": "condition",
    "status": "condition",
    "reason": "condition",
    "exception": "condition",
    "rule": "condition",
    "type": "condition",
    # misc
    "stage": "phase",
    "project_stage": "phase",
    "area": "location",
    "destination": "location",
    "origin": "location",
    "section": "source",
    "reference": "source",
}


# ---------------------------------------------------------------------------
# record loading
# ---------------------------------------------------------------------------


class Emission:
    """One claim emission, flattened to what the census needs."""

    __slots__ = ("run", "instance", "name", "scope")

    def __init__(self, run: str, instance: str, name: str, scope: dict | None) -> None:
        self.run = run
        self.instance = instance
        self.name = name
        self.scope = scope


def doc_files(runs_root: Path, run: str) -> list[Path]:
    """The document JSONL files of one run — ``campaign-log.jsonl`` is NOT a document."""
    return sorted(
        p for p in runs_root.joinpath(run).glob("*.jsonl") if p.name != "campaign-log.jsonl"
    )


def load_emissions(runs_root: Path, runs: tuple[str, ...]) -> list[Emission]:
    """Every claim emission in the given runs.

    A "claim emission" is one entry of a record's ``claims`` list, over EVERY record that
    carries one (both the per-pass ``chunk_pass`` records and the ``converged`` records) —
    the denominator the analysis document uses throughout.
    """
    out: list[Emission] = []
    for run in runs:
        for path in doc_files(runs_root, run):
            instance = path.name[: -len(".jsonl")]
            name = _DOC_ID_SUFFIX.sub("", instance)
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    claims = json.loads(line).get("claims")
                    if not claims:
                        continue
                    for claim in claims:
                        out.append(Emission(run, instance, name, claim.get("scope")))
    return out


def infer_language(instance: str) -> str:
    """Corpus-slug language inference (``-ru-`` / ``-en-`` / everything else)."""
    if "-ru-" in instance:
        return "ru"
    if "-en-" in instance:
        return "en"
    return "other"


# ---------------------------------------------------------------------------
# key classification (against the LIVE production tables)
# ---------------------------------------------------------------------------


def classify_key(raw_key) -> str:
    """``enum`` | ``alias`` | ``dropped`` for one raw scope key, using the live tables and the
    production casefold rule. The ``none`` sentinel classifies as ``enum`` (it IS in
    ``SCOPE_KEYS``) — matching how the census counts it; :func:`canonicalize_scope` strips it
    separately and it never appears in these records anyway (see ``--check``)."""
    key = str(raw_key).strip().casefold()
    if key in SCOPE_KEY_SET:
        return "enum"
    if key in scope_vote.SCOPE_KEY_ALIASES:
        return "alias"
    return "dropped"


def unmappable_count(scope: dict, alias_map: dict[str, str]) -> int:
    """How many of ``scope``'s keys canonicalization drops for being unmappable or ``None``-valued
    — i.e. every drop that is NOT a first-writer-wins collision. Subtracting this from the real
    canonicalizer's ``scope_keys_dropped`` counter yields the collision count without
    re-implementing the canonicalizer."""
    n = 0
    for raw_key, value in scope.items():
        key = str(raw_key).strip().casefold()
        if key == "none":
            continue
        target = key if key in SCOPE_KEY_SET else alias_map.get(key)
        if target is None or value is None:
            n += 1
    return n


@contextlib.contextmanager
def alias_overlay(extra: dict[str, str]) -> Iterator[dict[str, str]]:
    """Temporarily overlay ``extra`` onto the production ``SCOPE_KEY_ALIASES`` **in place**, so
    :func:`canonicalize_scope` — which resolves the table by module global — runs the candidate
    lever under exactly production semantics. Restores the original table on exit.

    This is the whole point of the file: the lever rows are produced by the shipped function,
    never by a copy of it."""
    original = dict(scope_vote.SCOPE_KEY_ALIASES)
    scope_vote.SCOPE_KEY_ALIASES.update(extra)
    try:
        yield dict(scope_vote.SCOPE_KEY_ALIASES)
    finally:
        scope_vote.SCOPE_KEY_ALIASES.clear()
        scope_vote.SCOPE_KEY_ALIASES.update(original)


def canon_blob(scope: dict | None) -> str:
    """The canonical-scope string claim identity hashes over (``identity.py`` canonical JSON)."""
    return json.dumps(
        canonicalize_scope(scope), sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )


# ---------------------------------------------------------------------------
# figure blocks
# ---------------------------------------------------------------------------


def census_totals(emissions: list[Emission]) -> dict:
    """§2.1 — corpus totals, key classification, and the claim-level outcome split."""
    key_class = collections.Counter()
    distinct: set[str] = set()
    distinct_dropped: set[str] = set()
    outcome = collections.Counter()
    scoped = 0
    key_emissions = 0
    for em in emissions:
        scope = em.scope
        if not scope:
            continue
        scoped += 1
        for raw_key in scope:
            key_emissions += 1
            distinct.add(str(raw_key))
            cls = classify_key(raw_key)
            key_class[cls] += 1
            if cls == "dropped":
                distinct_dropped.add(str(raw_key))
        counters: dict = {}
        canon = canonicalize_scope(scope, counters)
        dropped = counters.get("scope_keys_dropped", 0)
        collisions = dropped - unmappable_count(scope, scope_vote.SCOPE_KEY_ALIASES)
        if dropped == 0:
            outcome["intact"] += 1
        elif not canon:
            outcome["full"] += 1
        elif dropped == collisions:
            outcome["partial_collision_only"] += 1
        else:
            outcome["partial_offvocab"] += 1
        outcome["none_stripped"] += counters.get("scope_none_stripped", 0)
        outcome["collision_drops"] += collisions
    return {
        "claim_emissions": len(emissions),
        "scoped_claims": scoped,
        "key_emissions": key_emissions,
        "keys_enum": key_class["enum"],
        "keys_alias": key_class["alias"],
        "keys_dropped": key_class["dropped"],
        "distinct_keys": len(distinct),
        "distinct_dropped_keys": len(distinct_dropped),
        "outcome": dict(outcome),
    }


def dropped_key_index(emissions: list[Emission]) -> dict:
    """Per-dropped-key emissions, document sets (both denominators), language split."""
    freq = collections.Counter()
    by_instance = collections.defaultdict(set)
    by_name = collections.defaultdict(set)
    by_lang = collections.defaultdict(collections.Counter)
    for em in emissions:
        for raw_key in em.scope or {}:
            if classify_key(raw_key) != "dropped":
                continue
            key = str(raw_key).strip().casefold()
            freq[key] += 1
            by_instance[key].add(em.instance)
            by_name[key].add(em.name)
            by_lang[key][infer_language(em.instance)] += 1
    return {
        "freq": freq,
        "by_instance": by_instance,
        "by_name": by_name,
        "by_lang": by_lang,
    }


def concentration(freq: collections.Counter, cuts=(5, 10, 20, 50, 100, 200)) -> list[tuple]:
    """§2.3 — cumulative dropped emissions at the head cuts."""
    total = sum(freq.values())
    ranked = freq.most_common()
    rows = []
    cumulative = 0
    for i, (_key, n) in enumerate(ranked, 1):
        cumulative += n
        if i in cuts:
            rows.append((f"top {i}", cumulative, cumulative / total))
    rows.append((f"all {len(ranked)}", total, 1.0))
    return rows


def per_document(emissions: list[Emission], doc_key: str) -> dict:
    """§2.5 — per-document kept/dropped key emissions and the drop-rate distribution."""
    per = collections.defaultdict(collections.Counter)
    for em in emissions:
        doc = em.instance if doc_key == "instance" else em.name
        for raw_key in em.scope or {}:
            per[doc]["dropped" if classify_key(raw_key) == "dropped" else "kept"] += 1
    rates = {}
    for doc, counts in per.items():
        total = counts["kept"] + counts["dropped"]
        if total:
            rates[doc] = counts["dropped"] / total
    f4_dropped = sum(c["dropped"] for d, c in per.items() if d.startswith("f4-"))
    non_f4_dropped = sum(c["dropped"] for d, c in per.items() if not d.startswith("f4-"))
    return {
        "per": per,
        "rates": rates,
        "median_rate": statistics.median(rates.values()) if rates else 0.0,
        "min_doc": min(rates, key=lambda d: rates[d]) if rates else None,
        "max_doc": max(rates, key=lambda d: rates[d]) if rates else None,
        "f4_dropped": f4_dropped,
        "non_f4_dropped": non_f4_dropped,
    }


def arm_control(runs_root: Path, run: str) -> dict:
    """§2.5 — one replicate of one arm: distinct keys, dropped share, ``none`` sentinel count."""
    emissions = load_emissions(runs_root, (run,))
    distinct: set[str] = set()
    dropped = 0
    total = 0
    sentinel = 0
    for em in emissions:
        for raw_key in em.scope or {}:
            key = str(raw_key).strip().casefold()
            distinct.add(key)
            total += 1
            if key == "none":
                sentinel += 1
            elif classify_key(raw_key) == "dropped":
                dropped += 1
    return {
        "run": run,
        "docs": len(doc_files(runs_root, run)),
        "claim_emissions": len(emissions),
        "distinct_keys": len(distinct),
        "key_emissions": total,
        "dropped": dropped,
        "none_sentinel": sentinel,
        "distinct_dropped": len(
            {
                str(k).strip().casefold()
                for em in emissions
                for k in (em.scope or {})
                if classify_key(k) == "dropped"
            }
        ),
    }


def lever_blast_radius(emissions: list[Emission]) -> list[dict]:
    """§3 — the blast-radius table, simulated with the REAL canonicalizer under each candidate
    alias table (see :func:`alias_overlay`).

    * *scope-blind* — claims whose canonical scope is ``{}``.
    * *rescued* — reduction in scope-blind claims vs today's frozen table.
    * *re-mints* — claims whose canonical-scope string (the thing ``claim_id`` hashes) differs
      from what today's ``canonicalize_scope`` produces.
    * *collisions* — first-writer-wins value losses; reported both in total and NET of the
      2 that today's frozen table already incurs (``{"date": …, "time": …}`` — ``time``→``date``).
    """
    scopes = [em.scope for em in emissions if em.scope]

    def simulate(extra: dict[str, str]) -> dict:
        with alias_overlay(extra) as alias_map:
            blobs = []
            collisions = 0
            blind = 0
            for scope in scopes:
                counters: dict = {}
                canon = canonicalize_scope(scope, counters)
                collisions += counters.get("scope_keys_dropped", 0) - unmappable_count(
                    scope, alias_map
                )
                if not canon:
                    blind += 1
                blobs.append(
                    json.dumps(canon, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                )
        return {"blobs": blobs, "collisions": collisions, "blind": blind}

    base = simulate({})
    natural = {
        str(k).strip().casefold(): str(k).strip().casefold()
        for scope in scopes
        for k in scope
        if classify_key(k) == "dropped"
    }
    rows = [
        {
            "lever": "today (frozen)",
            "table_size": len(scope_vote.SCOPE_KEY_ALIASES),
            "blind": base["blind"],
            "rescued": None,
            "remints": None,
            "collisions_total": base["collisions"],
            "collisions_new": 0,
        }
    ]
    for label, extra in (
        ("L1 7-key W-render aliases", LEVER_L1_ALIASES),
        ("L2 measured alias table", LEVER_L2_ALIASES),
        ("L3 natural pass-through", natural),
    ):
        sim = simulate(extra)
        rows.append(
            {
                "lever": label,
                "table_size": len(scope_vote.SCOPE_KEY_ALIASES) + len(extra),
                "blind": sim["blind"],
                "rescued": base["blind"] - sim["blind"],
                "remints": sum(
                    1 for a, b in zip(base["blobs"], sim["blobs"], strict=True) if a != b
                ),
                "collisions_total": sim["collisions"],
                "collisions_new": sim["collisions"] - base["collisions"],
            }
        )
    return rows


# ---------------------------------------------------------------------------
# --check report
# ---------------------------------------------------------------------------


def _pct(n: float, d: float) -> str:
    return f"{(n / d * 100):.1f} %" if d else "—"


def check(runs_root: Path, doc_key: str) -> None:
    a0 = load_emissions(runs_root, A0_RUNS)
    instances = sorted({em.instance for em in a0})
    names = sorted({em.name for em in a0})

    print("=" * 78)
    print("OI-207 scope census — runs root:", runs_root)
    print("A0 replicates:", ", ".join(A0_RUNS), "| doc-key:", doc_key)
    print("=" * 78)

    print("\n## §2.1 corpus and denominator")
    for run in A0_RUNS:
        print(f"  {run}: {len(doc_files(runs_root, run))} document JSONL instances")
    print(f"  distinct doc instances (doc_id): {len(instances)}")
    print(f"  distinct doc names (slug w/o doc_id suffix): {len(names)}")
    collapsed = collections.Counter(_DOC_ID_SUFFIX.sub("", i) for i in instances)
    for name, n in sorted(collapsed.items()):
        if n > 1:
            print(f"    ! {name}: {n} doc_id instances of one named document")
    print(f"  document-run instances (instances × replicates): {len(instances) * len(A0_RUNS)}")

    tot = census_totals(a0)
    print("\n  | Quantity | Count | Share |")
    print(f"  | Claim emissions | {tot['claim_emissions']} | — |")
    print(
        f"  | …carrying a non-empty scope | {tot['scoped_claims']} | "
        f"{_pct(tot['scoped_claims'], tot['claim_emissions'])} of claims |"
    )
    print(f"  | Scope KEY emissions | {tot['key_emissions']} | — |")
    print(
        f"  | … in the frozen enum | {tot['keys_enum']} | {_pct(tot['keys_enum'], tot['key_emissions'])} |"
    )
    print(
        f"  | … recovered by the alias map | {tot['keys_alias']} | "
        f"{_pct(tot['keys_alias'], tot['key_emissions'])} |"
    )
    print(
        f"  | … DROPPED | {tot['keys_dropped']} | {_pct(tot['keys_dropped'], tot['key_emissions'])} |"
    )
    print(f"  | Distinct scope keys emitted | {tot['distinct_keys']} | — |")
    print(
        f"  | Distinct keys DROPPED | {tot['distinct_dropped_keys']} | "
        f"{_pct(tot['distinct_dropped_keys'], tot['distinct_keys'])} of distinct |"
    )

    out = tot["outcome"]
    scoped = tot["scoped_claims"]
    print("\n  claim-level outcome of running the REAL canonicalize_scope:")
    print(f"  | intact | {out['intact']} | {_pct(out['intact'], scoped)} |")
    print(
        f"  | partial — ≥1 off-vocabulary key lost | {out.get('partial_offvocab', 0)} | "
        f"{_pct(out.get('partial_offvocab', 0), scoped)} |"
    )
    print(
        f"  | partial — alias collision only (first-writer-wins) | "
        f"{out.get('partial_collision_only', 0)} | {_pct(out.get('partial_collision_only', 0), scoped)} |"
    )
    print(f"  | fully dropped -> {{}} | {out['full']} | {_pct(out['full'], scoped)} |")
    print(
        f"  (none-sentinel strips: {out.get('none_stripped', 0)}; "
        f"collision value-drops: {out.get('collision_drops', 0)})"
    )
    print(
        f"  fully-dropped share of ALL claim emissions: "
        f"{_pct(out['full'], tot['claim_emissions'])} ({out['full']}/{tot['claim_emissions']})"
    )

    idx = dropped_key_index(a0)
    freq, by_instance, by_name, by_lang = (
        idx["freq"],
        idx["by_instance"],
        idx["by_name"],
        idx["by_lang"],
    )

    print("\n## §2.2 head of the drop distribution (top 20)")
    print(f"  {'emissions':>9}  {'key':24} {'docs(inst)':>10} {'docs(name)':>10}  lang")
    for key, n in freq.most_common(20):
        langs = " · ".join(f"{k} {v}" for k, v in by_lang[key].most_common())
        print(f"  {n:9d}  {key:24} {len(by_instance[key]):10d} {len(by_name[key]):10d}  {langs}")

    print("\n## §2.3 concentration, tail, language")
    total_dropped = sum(freq.values())
    for label, cum, share in concentration(freq):
        print(f"  {label:12} {cum:7d}  {share:.1%}")
    cyr = [k for k in freq if _CYRILLIC.search(k)]
    print(
        f"  cyrillic-script keys: {len(cyr)} distinct, {sum(freq[k] for k in cyr)} emissions = "
        f"{_pct(sum(freq[k] for k in cyr), total_dropped)} of the drop"
    )
    for label, mapping in (("instance", by_instance), ("name", by_name)):
        single = [k for k in freq if len(mapping[k]) == 1]
        print(
            f"  single-document keys ({label} denominator, {len(set().union(*mapping.values()))} docs "
            f"emit dropped keys): {len(single)} keys / {sum(freq[k] for k in single)} emissions "
            f"({_pct(sum(freq[k] for k in single), total_dropped)})"
        )

    print("\n## §2.5 cross-arm control (one replicate per arm)")
    print(
        f"  {'run':8} {'docs':>5} {'distinct':>9} {'dropped':>8} {'key emis':>9} {'drop %':>8} {'none':>6}"
    )
    for run in CONTROL_RUNS:
        if not runs_root.joinpath(run).is_dir():
            continue
        a = arm_control(runs_root, run)
        print(
            f"  {a['run']:8} {a['docs']:5d} {a['distinct_keys']:9d} {a['dropped']:8d} "
            f"{a['key_emissions']:9d} {_pct(a['dropped'], a['key_emissions']):>8} "
            f"{a['none_sentinel']:6d}"
        )

    pd = per_document(a0, doc_key)
    print(f"\n  per-document drop rate ({doc_key} denominator, {len(pd['rates'])} docs):")
    print(f"    min {pd['rates'][pd['min_doc']]:.1%} ({pd['min_doc']})")
    print(f"    max {pd['rates'][pd['max_doc']]:.1%} ({pd['max_doc']})")
    print(f"    median {pd['median_rate']:.1%}")
    print(f"    f4-* dropped emissions: {pd['f4_dropped']}")
    print(
        f"    non-f4 (real-corpus) dropped emissions: {pd['non_f4_dropped']} "
        f"({_pct(pd['non_f4_dropped'], total_dropped)})"
    )
    print("\n  bilingual W-doc pairs — top scope keys:")
    for doc in sorted(d for d in pd["per"] if d.startswith("f4-")):
        keys = collections.Counter()
        for em in a0:
            if (em.instance if doc_key == "instance" else em.name) == doc:
                for raw_key in em.scope or {}:
                    keys[str(raw_key).strip().casefold()] += 1
        top = " · ".join(f"{k} {v}" for k, v in keys.most_common(6))
        print(f"    {doc:48} {top}")

    if runs_root.joinpath("a4-r1").is_dir():
        a4 = arm_control(runs_root, "a4-r1")
        print("\n## §2.6 v1.3 partial arm (a4-r1)")
        print(
            f"  {a4['docs']} documents · {a4['key_emissions']} key emissions · "
            f"{a4['dropped']} dropped ({_pct(a4['dropped'], a4['key_emissions'])}) · "
            f"{a4['distinct_dropped']} distinct dropped keys"
        )

    print("\n## §3 lever blast radius (REAL canonicalize_scope under each alias overlay)")
    print(
        f"  {'lever':28} {'size':>5} {'blind':>7} {'rescued':>8} {'re-mints':>9} "
        f"{'coll(new)':>10} {'coll(tot)':>10}"
    )
    for row in lever_blast_radius(a0):
        rescued = "—" if row["rescued"] is None else str(row["rescued"])
        remints = "—" if row["remints"] is None else str(row["remints"])
        print(
            f"  {row['lever']:28} {row['table_size']:5d} {row['blind']:7d} {rescued:>8} "
            f"{remints:>9} {row['collisions_new']:10d} {row['collisions_total']:10d}"
        )
    print(
        f"  (re-mint shares of the {tot['claim_emissions']} claim emissions; rescue shares of the "
        f"{out['full']} scope-blind claims)"
    )
    print("\ndone.")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--runs-root",
        type=Path,
        default=_REPO_ROOT / "eval" / "reports" / "session-28" / "ab" / "runs",
    )
    ap.add_argument("--doc-key", choices=("instance", "name"), default="instance")
    ap.add_argument("--check", action="store_true", help="print the full figure set")
    args = ap.parse_args(argv)
    if not args.runs_root.is_dir():
        print(f"runs root not found: {args.runs_root}", file=sys.stderr)
        return 2
    if not args.check:
        ap.print_help()
        return 0
    check(args.runs_root, args.doc_key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
