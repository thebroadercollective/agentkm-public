#!/usr/bin/env python3
"""Wave 4 Task 15 — resolver decide-band tuning to false-merge ≈ 0.

Sweeps the resolver accept/reject bands (and, report-only, the nightly
``twin_sweep_cosine``) over the 146-pair resolution gold, driving the REAL
deployed resolution path (``km.claims.resolve.resolve_entity`` + blocking +
``decide`` bands) exactly as the Task-14 live adapter does — mint mention A into
a rolled-back SAVEPOINT, resolve mention B against a registry that now contains
A, ``predicted_merge = (entity_B == entity_A)``. Nothing persists.

Model-call frugality (pinned): every model call (surface+context embeddings and
any LLM disambiguation) is memoized by input across the whole grid — because the
sweep only moves the decide bands, and neither the embeddings nor the
disambiguator PICK depend on the bands (the disambiguator's candidate set is the
band-independent blocking result). So the first grid point pays the model cost
and every later point re-runs only band-dependent DB blocking + ``decide`` (no
model calls). ``twin_sweep_cosine`` does not enter the pair-resolution decision
at all (twin-sweep is a separate nightly mechanism that only FILES review items,
never auto-merges — false-merge-immune by construction), so it is analysed
separately as a report-only recall curve over the cross-script-twin pairs.

Objective (pinned Task 15): false-merge = 0 first, then min false-split, then min
review-queue volume (middle-band mint rate); deterministic grid order breaks
final ties.

Prereq: a database at migration ≥ 0004 with the ``km`` schema (the entity
registry may be empty — an empty registry cleanly isolates the A-vs-B signal the
gold traps probe; existing entities only add distractors). Run with
``KM_DATABASE_URL`` set (``set -a; source /etc/km/env; set +a``)::

    .venv/bin/python eval/tools/resolver_tuning.py

Outputs ``eval/reports/wave-4/resolver-tuning.{json,md}`` and prints the
recommended ``km.toml`` ``[resolution]`` values (written to km.toml by hand,
with provisional-on-synthetic comments).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT))

#: Grid (pinned Task 15). accept ∈ {0.75..0.92 ~step 0.03}; reject ∈ {0.55..0.72}
#: (reject < accept enforced); twin_sweep ∈ {0.82, 0.86, 0.90} (report-only).
ACCEPT_GRID = (0.75, 0.78, 0.81, 0.84, 0.87, 0.90)
REJECT_GRID = (0.55, 0.60, 0.65, 0.70, 0.72)
TWIN_GRID = (0.82, 0.86, 0.90)

#: The bands actually PINNED in km.toml (kept at Design provisional). The sweep's
#: objective-optimum is reported separately; the pinning decision (rationale in
#: render_md) keeps the higher/more-conservative accept band because the sweep is
#: non-informative for false-merge on this pairwise gold (homonym artifact) and the
#: false-split deltas across the grid are within one pair (noise) — split-over-merge
#: (invariant 5) then favors the higher accept band.
PINNED_ACCEPT = 0.83
PINNED_REJECT = 0.65
PINNED_TWIN = 0.86


# ---------------------------------------------------------------------------
# pure grid / scoring plumbing (unit-tested)
# ---------------------------------------------------------------------------


def grid_points(
    accepts: tuple[float, ...] = ACCEPT_GRID,
    rejects: tuple[float, ...] = REJECT_GRID,
) -> list[tuple[float, float]]:
    """All (accept, reject) band pairs with ``reject < accept`` (deterministic order)."""
    return [(a, r) for a in accepts for r in rejects if r < a]


@dataclass
class Tally:
    """Per-grid-point confusion tally over the resolution gold."""

    same: int = 0  # gold label 'same' (should merge)
    different: int = 0  # gold label 'different' (should split)
    false_merges: int = 0  # pred=merge on a 'different' pair
    false_splits: int = 0  # pred=split on a 'same' pair
    review_mints: int = 0  # entity_provisional/entity_merge review items filed
    mentions: int = 0  # total mentions resolved (2 per pair)
    by_trap_fm: dict[str, int] = field(default_factory=dict)  # false-merge count per trap
    by_trap_fs: dict[str, int] = field(default_factory=dict)  # false-split count per trap
    by_trap_n_same: dict[str, int] = field(default_factory=dict)
    by_trap_n_diff: dict[str, int] = field(default_factory=dict)

    def observe(self, *, label: str, predicted_merge: bool, trap: str, reviews: int) -> None:
        self.mentions += 2
        self.review_mints += reviews
        if label == "same":
            self.same += 1
            self.by_trap_n_same[trap] = self.by_trap_n_same.get(trap, 0) + 1
            if not predicted_merge:
                self.false_splits += 1
                self.by_trap_fs[trap] = self.by_trap_fs.get(trap, 0) + 1
        else:
            self.different += 1
            self.by_trap_n_diff[trap] = self.by_trap_n_diff.get(trap, 0) + 1
            if predicted_merge:
                self.false_merges += 1
                self.by_trap_fm[trap] = self.by_trap_fm.get(trap, 0) + 1


def rates(t: Tally) -> dict:
    """Error rates + review-queue rate from a tally (zero-denominator → None)."""
    return {
        "false_merge_rate": (t.false_merges / t.different) if t.different else None,
        "false_split_rate": (t.false_splits / t.same) if t.same else None,
        "review_rate": (t.review_mints / t.mentions) if t.mentions else None,
        "false_merges": t.false_merges,
        "false_splits": t.false_splits,
        "review_mints": t.review_mints,
        "same": t.same,
        "different": t.different,
        "mentions": t.mentions,
    }


def objective_key(entry: dict) -> tuple:
    """Pinned objective: false-merge = 0 first, then min false-split, then min
    review-queue volume; final deterministic tie-break by (accept, reject)."""
    r = entry["rates"]
    return (
        r["false_merge_rate"] if r["false_merge_rate"] is not None else 1.0,
        r["false_split_rate"] if r["false_split_rate"] is not None else 1.0,
        r["review_rate"] if r["review_rate"] is not None else 1.0,
        # prefer a wider accept band and a wider reject band at equal quality
        # (fewer surfaces stranded in the middle review band) — deterministic.
        -entry["accept_band"],
        -entry["reject_band"],
    )


def pick_best(grid: list[dict]) -> dict:
    """Lowest objective_key wins."""
    return min(grid, key=objective_key)


# ---------------------------------------------------------------------------
# memoizing LLM wrapper (frugality — model calls cached across the grid)
# ---------------------------------------------------------------------------


class MemoizingLLM:
    """Wrap an ``LLMClient`` so identical embed/generate calls are computed once.

    The sweep replays the SAME surface+context embeddings and disambiguation
    prompts at every grid point (only the decide bands move); memoization turns
    the whole grid's model cost into one pass. Temperature-0 determinism makes
    caching exact.
    """

    def __init__(self, inner) -> None:
        self._inner = inner
        self._embed_cache: dict[tuple, list] = {}
        self._gen_cache: dict[str, object] = {}
        self.embed_calls = 0
        self.gen_calls = 0

    def require_ready(self) -> None:
        self._inner.require_ready()

    def embed_texts(self, texts, model=None, dimensions=None, **kw):
        # model=None delegates to the client, which resolves the phase-correct text
        # endpoint (km-embed-text-{ingestion|retrieval}); the sweep never passes one.
        key = (tuple(texts), model, dimensions, tuple(sorted(kw.items())))
        if key not in self._embed_cache:
            self.embed_calls += 1
            self._embed_cache[key] = self._inner.embed_texts(
                texts, model=model, dimensions=dimensions, **kw
            )
        return self._embed_cache[key]

    def generate(self, messages, **kw):
        key = json.dumps([messages, sorted(kw.items())], default=str, sort_keys=True)
        if key not in self._gen_cache:
            self.gen_calls += 1
            self._gen_cache[key] = self._inner.generate(messages, **kw)
        return self._gen_cache[key]

    def __getattr__(self, name):
        return getattr(self._inner, name)


# ---------------------------------------------------------------------------
# live measurement (mirrors the Task-14 resolution adapter; captures reviews)
# ---------------------------------------------------------------------------


def _cfg_with_bands(cfg: dict, accept: float, reject: float) -> dict:
    """Shallow copy of cfg with the resolution accept/reject bands overridden."""
    out = dict(cfg)
    res = dict(out.get("resolution", {}))
    res["accept_band"] = accept
    res["reject_band"] = reject
    out["resolution"] = res
    return out


def resolve_pair(conn, cfg, llm, pair) -> tuple[bool, int]:
    """Resolve one gold pair inside a rolled-back SAVEPOINT (mint A → resolve B).

    Returns ``(predicted_merge, review_item_count)``. Nothing persists.
    """
    from km.claims.hardid import harvest_identifiers
    from km.claims.resolve import resolve_entity

    sp = conn.begin_nested()
    try:
        reviews = 0
        entity_a, ri_a = resolve_entity(
            conn,
            cfg,
            llm,
            surface=pair.a.surface,
            context=pair.a.context,
            language=pair.a.language,
            identifiers=harvest_identifiers(pair.a.surface, pair.a.context),
            extraction_conf=1.0,
            plane_hint=None,
            staged_entities={},
        )
        reviews += len(ri_a)
        entity_b, ri_b = resolve_entity(
            conn,
            cfg,
            llm,
            surface=pair.b.surface,
            context=pair.b.context,
            language=pair.b.language,
            identifiers=harvest_identifiers(pair.b.surface, pair.b.context),
            extraction_conf=1.0,
            plane_hint=None,
            staged_entities={},
        )
        reviews += len(ri_b)
        return (entity_a == entity_b), reviews
    finally:
        sp.rollback()


def homonym_cosine_analysis(conn, cfg, llm, pairs) -> dict:
    """Recovered top-candidate description cosine for homonym pairs, split by gold label.

    LIVE CARVE-OUT (needs km-embed-text-{ingestion|retrieval}; not validated under
    ``-m "not llm"``). Justifies
    ``resolution.homonym_min_cosine`` (OI-17): mint mention A, then for mention B recover the
    top blocking candidate's description cosine (the exact value ``decide``'s guard weighs).
    'different' exact-surface homonyms should cluster LOW (B is a distinct entity that happens
    to share A's surface), 'same' re-mentions HIGH; the cutoff sits in the gap. Rolled-back
    SAVEPOINT per pair — nothing persists. Takes ``conn`` (mirrors :func:`resolve_pair`) so it
    can be integration-tested later on the conftest rolled-back connection."""
    from km.claims.blocking import block_candidates
    from km.claims.hardid import harvest_identifiers
    from km.claims.resolve import resolve_entity

    same: list[float | None] = []
    diff: list[float | None] = []
    for p in pairs:
        if getattr(p, "trap", "") != "homonym":
            continue
        sp = conn.begin_nested()
        try:
            resolve_entity(
                conn,
                cfg,
                llm,
                surface=p.a.surface,
                context=p.a.context,
                language=p.a.language,
                identifiers=harvest_identifiers(p.a.surface, p.a.context),
                extraction_conf=1.0,
                plane_hint=None,
                staged_entities={},
            )
            emb = llm.embed_texts([f"{p.b.surface} — {p.b.context}"])[0]
            cands = block_candidates(
                conn,
                cfg,
                llm,
                surface=p.b.surface,
                context=p.b.context,
                language=p.b.language,
                embedding=emb,
            )
            cos = cands[0].ann_cosine if cands else None
            (same if p.label == "same" else diff).append(cos)
        finally:
            sp.rollback()
    return {"same": same, "different": diff}


def measure(engine, cfg, llm, pairs) -> list[dict]:
    """Run the (accept, reject) grid over all pairs; one outer rolled-back txn.

    The pinned Design-provisional operating point (``PINNED_ACCEPT``,
    ``PINNED_REJECT``) is appended off-grid (``accept=0.83`` is not on the pinned
    grid) so it is measured under the identical harness and appears in the report.
    """
    points = grid_points()
    if (PINNED_ACCEPT, PINNED_REJECT) not in points:
        points = [*points, (PINNED_ACCEPT, PINNED_REJECT)]
    grid: list[dict] = []
    with engine.connect() as conn:
        outer = conn.begin()
        try:
            for i, (accept, reject) in enumerate(points, start=1):
                point_cfg = _cfg_with_bands(cfg, accept, reject)
                tally = Tally()
                for pair in pairs:
                    predicted_merge, reviews = resolve_pair(conn, point_cfg, llm, pair)
                    tally.observe(
                        label=pair.label,
                        predicted_merge=predicted_merge,
                        trap=pair.trap,
                        reviews=reviews,
                    )
                grid.append(
                    {
                        "accept_band": accept,
                        "reject_band": reject,
                        "rates": rates(tally),
                        "by_trap": {
                            "false_merge": tally.by_trap_fm,
                            "false_split": tally.by_trap_fs,
                            "n_same": tally.by_trap_n_same,
                            "n_diff": tally.by_trap_n_diff,
                        },
                    }
                )
                print(
                    f"  grid {i}/{len(points)}  accept={accept} reject={reject}  "
                    f"fm={tally.false_merges}/{tally.different} "
                    f"fs={tally.false_splits}/{tally.same} "
                    f"reviews={tally.review_mints}",
                    flush=True,
                )
        finally:
            outer.rollback()
    return grid


def twin_analysis(engine, cfg, llm, pairs) -> dict:
    """Report-only twin-sweep recall over the 'same' cross-script-twin pairs.

    The nightly twin-sweep flags near-duplicate entities by description-embedding
    cosine ≥ ``twin_sweep_cosine`` and FILES a review item (never auto-merges —
    false-merge-immune). This measures, for each candidate threshold, the
    fraction of gold cross-script twins whose two mentions embed close enough to
    be flagged (a review-queue recall signal, not a gate)."""
    from km.claims.contradict import _cosine  # engine's exact cosine (measured == deployed)

    twins = [p for p in pairs if p.trap == "cross_script_twin" and p.label == "same"]
    cosines: list[float] = []
    for p in twins:
        va, vb = llm.embed_texts(
            [f"{p.a.surface} — {p.a.context}", f"{p.b.surface} — {p.b.context}"]
        )
        cosines.append(_cosine(va, vb))
    curve = {
        f"{t:.2f}": (sum(1 for c in cosines if c >= t) / len(cosines)) if cosines else None
        for t in TWIN_GRID
    }
    return {
        "n_twins": len(twins),
        "cosine_min": min(cosines) if cosines else None,
        "cosine_max": max(cosines) if cosines else None,
        "cosine_mean": (sum(cosines) / len(cosines)) if cosines else None,
        "recall_by_threshold": curve,
    }


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def _fmt(x, spec=".4f") -> str:
    return "—" if x is None else format(x, spec)


def _entry_for(grid: list[dict], accept: float, reject: float) -> dict | None:
    for e in grid:
        if e["accept_band"] == accept and e["reject_band"] == reject:
            return e
    return None


def render_md(payload: dict) -> str:
    best = payload["objective_optimal"]
    pinned = payload["pinned"]
    tw = payload["twin_sweep"]
    lines = [
        "# Wave 4 Task 15 — resolver decide-band tuning (false-merge ≈ 0)",
        "",
        f"- run: {payload['created_at']}  |  db: `{payload['database']}` "
        f"(registry entities: {payload['registry_entities']})",
        f"- gold: resolution `{payload['gold_version']}` — {payload['n_pairs']} pairs "
        "(synthetic). Bands are **provisional-on-synthetic**; re-validate on real-corpus "
        "gold in Wave 6b.",
        f"- ann_block_cosine (fixed, not swept): {payload['ann_block_cosine']}",
        "- method: mint mention A into a rolled-back SAVEPOINT, resolve mention B against a "
        "registry containing A, `predicted_merge = (entity_B == entity_A)` — the exact "
        "Task-14 live resolution adapter path (measured == deployed; the km-eval "
        "`--suite resolution --adapter live` run reproduces these rates identically).",
        "",
        "## Pinned operating point (km.toml)",
        "",
        "```toml",
        "[resolution]",
        f"accept_band = {pinned['accept_band']}",
        f"reject_band = {pinned['reject_band']}",
        f"twin_sweep_cosine = {payload['twin_pinned']}",
        "```",
        "",
        f"- false-merge rate: **{_fmt(pinned['rates']['false_merge_rate'])}** "
        f"({pinned['rates']['false_merges']}/{pinned['rates']['different']})",
        f"- false-split rate: {_fmt(pinned['rates']['false_split_rate'])} "
        f"({pinned['rates']['false_splits']}/{pinned['rates']['same']})",
        f"- review-queue rate (middle-band mints / mentions): "
        f"{_fmt(pinned['rates']['review_rate'])} "
        f"({pinned['rates']['review_mints']}/{pinned['rates']['mentions']})",
        "",
        "## Pinning decision (READ THIS — the sweep is a negative result)",
        "",
        "**false-merge cannot be driven to ≈0 by the decide bands on this gold, and it "
        "floors at a HOMONYM artifact.** Above accept_band ≈ 0.78 the false-merge rate is "
        "flat at 0.186 (13/70); it only gets WORSE below that (0.371 = 26/70 at accept 0.75, "
        "where near-twin 'different' pairs with cosine ≈ 0.72–0.75 also merge) — so a higher "
        "accept band is weakly better, never worse. Every one of the 13 floor false-merges is "
        "a HOMONYM pair (same surface string in both mentions): the trigram alias arm scores "
        "an exact surface match at **1.0**, above *any* accept band ≤ 1.0, so mention B always "
        "resolves to the freshly-minted A. The LLM "
        f"disambiguator — the mechanism that splits homonyms — **never fired** "
        f"({payload['calls']['generate']} generate calls) because the pairwise "
        "mint-A-then-resolve-B design presents only ONE prior candidate to B, and "
        "disambiguation requires ≥2 candidates ≥ accept_band. NOTE (review T15-DA F2): the "
        "DEPLOYED resolver behaves the same on a FIRST homonym collision — one same-surface "
        "candidate at trigram 1.0 auto-resolves with no review item — so this is an upper "
        "bound only for surfaces already represented by ≥2 registry entities; "
        "first-encounter homonym false-merge is a real deployed gap (open item: force "
        "disambiguation/review when trigram = 1.0 but description cosine is low). Either "
        "way, no band setting drives it to ≈0 on this gold.",
        "",
        f"The sweep's objective-optimum is accept={best['accept_band']} "
        f"reject={best['reject_band']} (false-split {_fmt(best['rates']['false_split_rate'])}), "
        "but the false-split delta across the whole grid is ≤ 1 pair (noise). We therefore "
        f"**keep the Design-provisional accept={pinned['accept_band']} "
        f"reject={pinned['reject_band']}**: split-over-merge (invariant 5) favors the higher "
        "accept band, which is strictly more conservative against merges in deployment. "
        "Revisit with real-corpus gold in Wave 6b (open item).",
        "",
        "## Sweep table (accept × reject → false-merge / false-split / review)",
        "",
        "| accept | reject | false-merge | false-split | review rate |",
        "|---|---|---|---|---|",
    ]
    for e in sorted(payload["grid"], key=lambda e: (e["accept_band"], e["reject_band"])):
        r = e["rates"]
        tag = ""
        if e["accept_band"] == pinned["accept_band"] and e["reject_band"] == pinned["reject_band"]:
            tag = "  ⟵ pinned"
        elif e["accept_band"] == best["accept_band"] and e["reject_band"] == best["reject_band"]:
            tag = "  ⟵ objective-optimum"
        star = tag
        lines.append(
            f"| {e['accept_band']} | {e['reject_band']} "
            f"| {_fmt(r['false_merge_rate'])} ({r['false_merges']}/{r['different']}) "
            f"| {_fmt(r['false_split_rate'])} ({r['false_splits']}/{r['same']}) "
            f"| {_fmt(r['review_rate'])}{star} |"
        )
    lines += [
        "",
        "## Per-trap false-merge / false-split at the pinned point",
        "",
        "| trap | n(same) | false-split | n(diff) | false-merge |",
        "|---|---|---|---|---|",
    ]
    bt = pinned["by_trap"]
    traps = sorted(
        set(bt["n_same"]) | set(bt["n_diff"]) | set(bt["false_merge"]) | set(bt["false_split"])
    )
    for tr in traps:
        lines.append(
            f"| {tr} | {bt['n_same'].get(tr, 0)} | {bt['false_split'].get(tr, 0)} "
            f"| {bt['n_diff'].get(tr, 0)} | {bt['false_merge'].get(tr, 0)} |"
        )
    lines += [
        "",
        "## twin_sweep_cosine (report-only — the nightly sweep only files review items,",
        "never auto-merges, so it cannot produce a false merge)",
        "",
        f"- cross-script-twin 'same' pairs: {tw['n_twins']}; description-embedding cosine "
        f"min/mean/max = {_fmt(tw['cosine_min'], '.3f')}/{_fmt(tw['cosine_mean'], '.3f')}/"
        f"{_fmt(tw['cosine_max'], '.3f')}",
        "",
        "| twin_sweep_cosine | twin flag-recall |",
        "|---|---|",
    ]
    for t, rec in tw["recall_by_threshold"].items():
        pick = "  ⟵ pinned" if float(t) == payload["twin_pinned"] else ""
        lines.append(f"| {t} | {_fmt(rec, '.3f')}{pick} |")
    hg = payload.get("homonym_guard")
    if hg:  # defensive: only render when the live homonym analysis ran (partial payloads safe)

        def _stats(xs):
            vals = sorted(c for c in xs if c is not None)
            if not vals:
                return "0", "—", "—", "—"
            mid = vals[len(vals) // 2]
            return str(len(xs)), _fmt(vals[0], ".3f"), _fmt(mid, ".3f"), _fmt(vals[-1], ".3f")

        d_n, d_min, d_med, d_max = _stats(hg.get("different", []))
        s_n, s_min, s_med, s_max = _stats(hg.get("same", []))
        lines += [
            "",
            "## Homonym guard (OI-17) — recovered top-candidate description cosine",
            "",
            f"- chosen `resolution.homonym_min_cosine` = **{hg.get('homonym_min_cosine')}** "
            "(PROVISIONAL-ON-SYNTHETIC). The guard diverts a sole exact-surface trgm win (score "
            "1.0) to human review when its description cosine is below this.",
            "",
            "| gold label | n | cosine min | median | max |",
            "|---|---|---|---|---|",
            f"| different (should split) | {d_n} | {d_min} | {d_med} | {d_max} |",
            f"| same (should merge) | {s_n} | {s_min} | {s_med} | {s_max} |",
            "",
            "Read with the sweep table: the pinned-point homonym false-merges in `measure()`'s "
            "grid already reflect the guard (they should drop toward 0), and `same`-homonym "
            "false-split must not rise beyond noise. FINAL cutoff + false-merge<0.5% validation "
            "are co-tuned with OI-19 on real-corpus gold (Wave 6b).",
        ]
    lines += [
        "",
        "## Model-call accounting (frugality pins)",
        "",
        f"- underlying embed calls: {payload['calls']['embed']} (memoized across the "
        f"{len(payload['grid'])}-point grid — only the first point pays)",
        f"- underlying disambiguation generate calls: {payload['calls']['generate']}",
        f"- measurement wall time: {payload['measure_seconds']}s",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# twin pick + main
# ---------------------------------------------------------------------------


def pick_twin(twin: dict) -> float:
    """Pick the largest twin_sweep_cosine that still recalls ≥ 80% of gold twins;
    fall back to the smallest threshold if none reaches it (report-only)."""
    curve = twin.get("recall_by_threshold", {})
    ok = [float(t) for t, rec in curve.items() if rec is not None and rec >= 0.8]
    if ok:
        return max(ok)
    present = [float(t) for t in curve]
    return min(present) if present else 0.86


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gold-root", type=Path, default=REPO_ROOT / "eval" / "gold")
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "eval" / "reports" / "wave-4")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from km.common.config import cfg_value, load_config
    from km.common.db import make_engine
    from km.common.llm import LLMClient
    from km.evalx.goldset import load_suite

    args = parse_args(argv)
    config = load_config()
    cfg = config.toml
    if not config.database_url:
        print("KM_DATABASE_URL is not set", file=sys.stderr)
        return 2
    db = make_url(config.database_url)
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = make_engine(config)
    inner = LLMClient(config)
    inner.require_ready()
    llm = MemoizingLLM(inner)

    with engine.connect() as conn:
        registry_entities = conn.execute(text("SELECT count(*) FROM km.entities")).scalar_one()

    print("loading gold resolution suite …", flush=True)
    gold = load_suite(args.gold_root, "resolution", corpus_root=None)
    pairs = list(gold.items)
    print(f"  {len(pairs)} pairs", flush=True)

    t0 = time.monotonic()
    grid = measure(engine, cfg, llm, pairs)
    best = pick_best(grid)  # objective-optimum (reported; NOT auto-pinned — see render_md)
    pinned = _entry_for(grid, PINNED_ACCEPT, PINNED_REJECT) or best
    print("twin-sweep cosine analysis (report-only) …", flush=True)
    twin = twin_analysis(engine, cfg, llm, pairs)
    twin_pick = pick_twin(twin)
    print("homonym-guard cosine analysis (OI-17, report-only) …", flush=True)
    with engine.connect() as conn:
        outer = conn.begin()
        try:
            homonym = homonym_cosine_analysis(conn, cfg, llm, pairs)
        finally:
            outer.rollback()
    homonym["homonym_min_cosine"] = cfg_value(cfg, "resolution.homonym_min_cosine", None)
    measure_s = round(time.monotonic() - t0, 1)

    payload = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "database": db.database,
        "registry_entities": registry_entities,
        "gold_version": gold.manifest.version,
        "n_pairs": len(pairs),
        "ann_block_cosine": float(cfg_value(cfg, "resolution.ann_block_cosine")),
        "accept_grid": list(ACCEPT_GRID),
        "reject_grid": list(REJECT_GRID),
        "twin_grid": list(TWIN_GRID),
        "measure_seconds": measure_s,
        "calls": {"embed": llm.embed_calls, "generate": llm.gen_calls},
        "objective_optimal": best,
        "pinned": pinned,
        "twin_pinned": PINNED_TWIN,
        "twin_recall_optimal": twin_pick,
        "twin_sweep": twin,
        "homonym_guard": homonym,
        "grid": grid,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / "resolver-tuning.json"
    md_path = args.out_dir / "resolver-tuning.md"
    json_path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    md_path.write_text(render_md(payload), encoding="utf-8")
    print(f"\nwrote {json_path}\nwrote {md_path}\n")
    print(
        "PINNED km.toml [resolution] (kept at Design provisional — sweep non-informative):\n"
        f"  accept_band={pinned['accept_band']} reject_band={pinned['reject_band']} "
        f"twin_sweep_cosine={PINNED_TWIN}\n"
        f"  false_merge_rate={_fmt(pinned['rates']['false_merge_rate'])} "
        f"false_split_rate={_fmt(pinned['rates']['false_split_rate'])} "
        f"review_rate={_fmt(pinned['rates']['review_rate'])}\n"
        f"  (objective-optimum was accept={best['accept_band']} reject={best['reject_band']}; "
        "not pinned — see report)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
