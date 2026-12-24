"""Compare 2–3 runs against a reference run (DESIGN §8.4; API-CONTRACT "Compare").

Always reads each run's CURRENT scoring. A comparison is refused (``refused: {reason}``) — per suite — when
the runs were made under different km shas, unless they ran the SAME pack id and stored the SAME suite
fingerprint (:mod:`kmeval.fingerprint`: the suite asks, scores and judges the same under both), or when they
differ in pack id, scorer version, judge identity or judge prompt sha, when a judge-dependent suite's judge
identity was not read or its judge canaries are unreliable (too few right, or too many without a judgement)
or unmeasured on either side, when the runs' keyed deviations for that suite's config keys differ (e.g.
``extraction.passes_max`` 2 vs 3; D3/D9 rows are per-candidate and exempt), or when the runs' unit sets
differ. Refused suites are left out of ``suites``; the reason names each of them.

Per suite:

- ``verdicts``: a paired bootstrap of per-unit headline scores (run - reference, raw units) over the
  shared units (resampling CLUSTERS when the scorings' units carry ``_cluster``, DESIGN §4.4a), the
  verdict rule of :mod:`kmeval.stats.verdict`, and the server-written sentence. The noise floor and
  MDD are the pack calibration copied into the reference's scoring; without them the sentence says
  "not calibrated". In a judged suite it ends "Judged X of Y units." and says when the same units have no
  judgement in both runs (they are left out of the pairing; units missing on ONE side refuse the suite);
  ``judged`` / ``units`` carry X and Y. Each verdict also carries ``by_language`` (DESIGN §8.4: overall AND
  per language):
  ``{en|ru|zh: {verdict, delta, ci_lo, ci_hi, noise_floor, mdd, sentence}}`` for the languages both runs
  scored, using the per-language calibration (a language-local regression gets its own sentence).
- ``metrics``: every registry metric any run reports, per language; ``best`` follows the registry
  direction (ties are all best); ``sig_vs_ref`` = the paired 95% CI of (run - reference) excludes 0,
  computed on per-unit values: the unit score for the headline, else the unit's numeric
  ``item_results.metrics[metric_id]`` when every shared unit carries one (otherwise False: no per-unit
  basis, so no paired claim is made).
- ``issues_diff``: per issue the per-run count + overall rate and a change class of the non-reference
  runs against the reference (``new`` / ``gone`` / ``worse`` / ``better`` / ``same``).
- ``items``: per unit the per-run scores and their spread (max - min), sorted by spread (desc, then unit
  id), top 50.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from kmeval.judge import RELIABLE_LOWER_BOUND
from kmeval.registry import AGG_LANGUAGES, LANGUAGES, SUITES, metric
from kmeval.scoring.core import (
    calibration_flags,
    calibration_of,
    calibration_sha,
    current_scoring,
    disqualifier_counts,
    parse_suite_map,
    scoring_header,
    scoring_suites,
    suite_results,
    unit_clusters,
    unit_counts,
    unit_scores,
    uses_judge,
)
from kmeval.stats import (
    DEFAULT_RESAMPLES,
    DEFAULT_SEED,
    UnitSetMismatch,
    disqualifier_tokens,
    paired_bootstrap_delta,
    sentence,
    verdict,
)

TOP_ITEMS = 50
SIG_RESAMPLES = 2_000
_EPS = 1e-12


def _loads(s: str | None, default: Any) -> Any:
    return json.loads(s) if s else default


def run_summary(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """The API's RunSummary for a run, headline from its current scoring (null when unscored)."""
    r = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if r is None:
        raise KeyError(f"no run {run_id}")
    sid = current_scoring(conn, run_id)
    headline: dict[str, Any] | None = None
    if sid is not None:
        headline = {}
        for suite in scoring_suites(conn, sid):
            h = suite_results(conn, sid, suite)
            headline[suite] = {
                "value": h["headline"]["value"],
                "ci_lo": h["headline"]["ci_lo"],
                "ci_hi": h["headline"]["ci_hi"],
                "disqualified": bool(h["disqualifiers"]),
            }
    return {
        "id": r["id"],
        "created_at": r["created_at"],
        "status": r["status"],
        "model_name": r["model_name"],
        "quantization": r["quantization"],
        "candidate_model": r["candidate_model"],
        "suites": _loads(r["suites"], []),
        "pack_ids": _loads(r["pack_ids"], {}),
        "km_sha": r["km_sha"],
        "saved": bool(r["saved"]),
        "name": r["name"],
        "description": r["description"],
        "headline": headline,
    }


def _display_names(summaries: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    base = {s["id"]: (s["name"] or s["model_name"] or s["id"]) for s in summaries}
    counts: dict[str, int] = {}
    for v in base.values():
        counts[v] = counts.get(v, 0) + 1
    return {k: (v if counts[v] == 1 else f"{v} (run {k[:8]})") for k, v in base.items()}


def _canary_refusal(header: Mapping[str, Any], suite: str, name: str) -> str | None:
    """Why the judge canaries of one scoring do not back a comparison, or None when they do."""
    c = header["judge_canary"].get(suite)
    if c is None:
        return f"judge canaries not measured for {name}"
    if c["reliable"]:
        return None
    why = []
    if c["lo"] is None or c["lo"] < RELIABLE_LOWER_BOUND:
        why.append(f"canary Wilson lower bound < {RELIABLE_LOWER_BOUND}")
    if c["unanswered"]:
        why.append(f"{c['unanswered']} of {c['asked']} canaries unanswered")
    if c["short_kinds"]:
        why.append(f"mostly unanswered: {', '.join(c['short_kinds'])}")
    return f"judge unreliable for {name} ({', '.join(why)})"


def _judged_note(
    a: Mapping[str, float], b: Mapping[str, float], ca: Mapping[str, int], cb: Mapping[str, int]
) -> tuple[int, int, str]:
    """``(judged, units, sentence)`` for one pair and language: the units both runs have a judgement on, of
    the suite's units. ``ca`` / ``cb`` are the two runs' :func:`unit_counts` cells."""
    judged, total = len(set(a) & set(b)), max(ca["total"], cb["total"])
    text = f" Judged {judged} of {total} units."
    missing = total - judged
    if missing and set(a) == set(b):
        same = f"the same {missing} units have" if missing != 1 else "the same unit has"
        text = text[:-1] + f": {same} no judgement in both runs, so this says nothing about them."
    return judged, total, text


def _unit_metric_values(
    conn: sqlite3.Connection, scoring_id: str, suite: str, metric_id: str, language: str
) -> dict[str, float | None]:
    q = "SELECT unit_id, metrics FROM item_results WHERE scoring_id = ? AND suite = ?"
    args: list[Any] = [scoring_id, suite]
    if language != "all":
        q += " AND language = ?"
        args.append(language)
    out: dict[str, float | None] = {}
    for r in conn.execute(q, args):
        v = json.loads(r["metrics"]).get(metric_id)
        out[r["unit_id"]] = float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
    return out


def _paired_sig(
    a: Mapping[str, float | None],
    b: Mapping[str, float | None],
    n: int,
    seed: int,
    clusters: Mapping[str, str] | None = None,
) -> bool:
    shared = set(a) & set(b)
    if not shared or set(a) != set(b) or any(a[u] is None or b[u] is None for u in shared):
        return False
    aa = {u: v for u, v in a.items() if v is not None}
    bb = {u: v for u, v in b.items() if v is not None}
    pd = paired_bootstrap_delta(aa, bb, n=n, seed=seed, clusters=_cover(clusters, shared))
    return pd.lo > 0 or pd.hi < 0


def _clusters_of(
    conn: sqlite3.Connection, scorings: Sequence[str], suite: str, language: str = "all"
) -> dict[str, str] | None:
    """The persisted unit clusters (DESIGN §4.4a) of the given scorings, the first scoring's winning on a
    clash; None when no scoring's units are clustered (the plain unit bootstrap)."""
    out: dict[str, str] = {}
    for sid in reversed(list(scorings)):
        out.update(unit_clusters(conn, sid, suite, language))
    return out or None


def _cover(clusters: Mapping[str, str] | None, units: Iterable[str]) -> dict[str, str] | None:
    """``clusters`` restricted to ``units``, an unclustered unit being its own cluster (None stays None)."""
    if clusters is None:
        return None
    return {u: clusters.get(u, f"unit:{u}") for u in units}


def _best_flags(values: Sequence[float | None], higher: bool) -> list[bool]:
    present = [v for v in values if v is not None]
    if not present:
        return [False] * len(values)
    target = max(present) if higher else min(present)
    return [v is not None and abs(v - target) <= _EPS for v in values]


def _change(ref: tuple[int, float], others: Sequence[tuple[int, float]]) -> str:
    rc, rr = ref
    if rc == 0 and any(c > 0 for c, _ in others):
        return "new"
    if rc > 0 and all(c == 0 for c, _ in others):
        return "gone"
    if any(r > rr + _EPS for _, r in others):
        return "worse"
    if all(r < rr - _EPS for _, r in others):
        return "better"
    return "same"


#: Per suite, the config-key prefixes whose deviation values change what that suite measures.
_SUITE_SETTING_PREFIXES: dict[str, tuple[str, ...]] = {
    "extract": ("extraction.",),
    "generate": ("composer.", "retrieval"),
    "adjudication": ("adjudication.",),
}
#: Deviation ids left out of the settings check: RUN-ANYWAY / T-CORRUPT are handled elsewhere; D3 (the
#: prompt row keyed by the candidate root) and D9 (the candidate's own context window) are properties of
#: the candidate, so they legitimately differ between the runs being compared.
_SETTING_EXEMPT_IDS = frozenset({"RUN-ANYWAY", "T-CORRUPT", "D3", "D9"})


def _run_settings(devs: Iterable[Any], suite: str) -> dict[str, str]:
    """``{key: kmeval value}`` of a run's keyed deviations that bear on ``suite`` (owner ruling R-139-11:
    extract saturation went 2 -> 3 passes, so a 2-pass run is never compared with a 3-pass one)."""
    prefixes = _SUITE_SETTING_PREFIXES.get(suite, ())
    out: dict[str, str] = {}
    for d in devs:
        if not isinstance(d, dict) or d.get("id") in _SETTING_EXEMPT_IDS:
            continue
        key = d.get("key")
        if not isinstance(key, str) or key.startswith("prompts.") or not key.startswith(prefixes):
            continue
        out[key] = str(d.get("kmeval"))
    return out


def _pin_refusal(
    conn: sqlite3.Connection,
    suite: str,
    ids: Sequence[str],
    summaries: Mapping[str, Mapping[str, Any]],
    names: Mapping[str, str],
) -> str | None:
    """Why runs made under different AgentKM versions cannot be compared for this suite, or None."""
    prints: dict[str, str | None] = {}
    for r in ids:
        row = conn.execute("SELECT suite_fingerprints FROM runs WHERE id = ?", (r,)).fetchone()
        prints[r] = _loads(row["suite_fingerprints"], {}).get(suite)
    known = {p for p in prints.values() if p is not None}
    if len(known) > 1:
        return (
            f"{suite}: what the test asks or how it is scored changed between the runs; run the baseline"
            " again on today's pack"
        )
    pins = {summaries[r]["km_sha"] for r in ids}
    if len(pins) == 1:
        return None
    if old := [names[r] for r in ids if prints[r] is None]:
        return (
            f"{suite}: the runs were made with different versions of AgentKM ({', '.join(sorted(pins))}), and"
            f" kmeval did not record yet what the version of {' and '.join(old)} asks, so nobody can tell"
            " whether the test stayed the same; run the baseline again on today's pack"
        )
    return None


def _suite_refusals(
    conn: sqlite3.Connection,
    suite: str,
    ids: Sequence[str],
    summaries: Mapping[str, Mapping[str, Any]],
    scorings: Mapping[str, str],
    headers: Mapping[str, Mapping[str, Any]],
    names: Mapping[str, str],
) -> list[str]:
    reasons: list[str] = []
    settings: dict[str, dict[str, str]] = {}
    for r in ids:
        row = conn.execute("SELECT deviations FROM runs WHERE id = ?", (r,)).fetchone()
        devs = json.loads(row["deviations"] or "[]") if row else []
        if any(isinstance(d, dict) and d.get("id") == "T-CORRUPT" for d in devs):
            reasons.append(
                f"{suite}: {names[r]} is a TEST-ONLY calibration arm (T-CORRUPT), never a candidate"
            )
        settings[r] = _run_settings(devs, suite)
    keys = sorted({k for s in settings.values() for k in s})
    differing = [k for k in keys if len({settings[r].get(k) for r in ids}) != 1]
    if differing:
        detail = "; ".join(
            f"{k}: {' vs '.join(settings[r].get(k, '<unset>') for r in ids)}" for k in differing
        )
        reasons.append(f"{suite}: runs measured under different settings ({detail}) — not comparable")
    if len({calibration_sha(conn, scorings[r], suite) for r in ids}) != 1:
        reasons.append(f"{suite}: scored under different pack calibrations (re-score first)")
    packs = {summaries[r]["pack_ids"].get(suite) for r in ids}
    if len(packs) != 1 or None in packs:
        reasons.append(f"{suite}: different pack ids ({', '.join(sorted(str(p) for p in packs))})")
    if why := _pin_refusal(conn, suite, ids, summaries, names):
        reasons.append(why)
    rows = {r: conn.execute("SELECT * FROM scorings WHERE id = ?", (scorings[r],)).fetchone() for r in ids}
    versions = {parse_suite_map(rows[r]["scorer_version"]).get(suite) for r in ids}
    if len(versions) != 1:
        reasons.append(f"{suite}: mismatched scorer versions")
    if uses_judge(suite):
        unread = [names[r] for r in ids if not rows[r]["judge_id"]]
        if unread:
            reasons.append(
                f"{suite}: the judge's identity was not read for {', '.join(unread)} (re-score first)"
            )
        elif len({rows[r]["judge_id"] for r in ids}) != 1:
            reasons.append(f"{suite}: judged by different judges (re-score first)")
        if len({parse_suite_map(rows[r]["judge_prompt_sha"]).get(suite) for r in ids}) != 1:
            reasons.append(f"{suite}: different judge prompts (re-score first)")
        for r in ids:
            if headers[r].get("judge_drift", {}).get(suite):
                reasons.append(
                    f"{suite}: the judge model changed while {names[r]} was scored (re-score first)"
                )
            canary = _canary_refusal(headers[r], suite, names[r])
            if canary:
                reasons.append(f"{suite}: {canary}")
    return reasons


def compare(
    conn: sqlite3.Connection,
    run_ids: Sequence[str],
    reference: str,
    *,
    n_resamples: int = DEFAULT_RESAMPLES,
    sig_resamples: int = SIG_RESAMPLES,
    seed: int = DEFAULT_SEED,
    unit_tolerance: float = 0.0,
) -> dict[str, Any]:
    """The API-CONTRACT compare JSON for 2–3 runs and a reference among them (see module doc)."""
    ids = list(dict.fromkeys(run_ids))
    if not 2 <= len(ids) <= 3:
        raise ValueError("compare takes 2 or 3 distinct runs")
    if reference not in ids:
        raise ValueError("the reference must be one of the compared runs")
    summaries = {r: run_summary(conn, r) for r in ids}
    names = _display_names(list(summaries.values()))
    out: dict[str, Any] = {"reference": reference, "runs": [summaries[r] for r in ids], "suites": {}}
    reasons: list[str] = []
    unscored = [names[r] for r in ids if current_scoring(conn, r) is None]
    if unscored:
        out["refused"] = {"reason": f"no current scoring for {', '.join(unscored)}"}
        return out
    scorings = {r: current_scoring(conn, r) or "" for r in ids}
    headers = {r: scoring_header(conn, scorings[r]) for r in ids}
    common = [s for s in SUITES if all(s in scoring_suites(conn, scorings[r]) for r in ids)]
    if not common:
        out["refused"] = {"reason": "the runs share no scored suite"}
        return out
    others = [r for r in ids if r != reference]
    for k, suite in enumerate(common):
        why = _suite_refusals(conn, suite, ids, summaries, scorings, headers, names)
        if why:
            reasons.extend(why)
            continue
        try:
            block = _compare_suite(
                conn,
                suite,
                ids,
                reference,
                others,
                scorings,
                names,
                n_resamples,
                sig_resamples,
                seed + 100 * k,
                unit_tolerance,
            )
        except UnitSetMismatch as e:
            reasons.append(f"{suite}: {e}")
            continue
        out["suites"][suite] = block
    if reasons:
        out["refused"] = {"reason": "; ".join(reasons)}
    return out


def _compare_suite(
    conn: sqlite3.Connection,
    suite: str,
    ids: Sequence[str],
    reference: str,
    others: Sequence[str],
    scorings: Mapping[str, str],
    names: Mapping[str, str],
    n_resamples: int,
    sig_resamples: int,
    seed: int,
    unit_tolerance: float,
) -> dict[str, Any]:
    sdef = SUITES[suite]
    hdef = metric(suite, sdef.headline)
    ref_sid = scorings[reference]
    cal = calibration_of(conn, ref_sid, suite)
    flags = calibration_flags(conn, ref_sid, suite)
    scores = {r: unit_scores(conn, scorings[r], suite) for r in ids}
    disq = {r: disqualifier_counts(conn, scorings[r], suite) for r in ids}
    counts = {r: unit_counts(conn, scorings[r], suite) for r in ids} if uses_judge(suite) else None
    verdicts: list[dict[str, Any]] = []

    def one_verdict(r: str, lang: str, k: int) -> dict[str, Any] | None:
        a = scores[r] if lang == "all" else unit_scores(conn, scorings[r], suite, lang)
        b = scores[reference] if lang == "all" else unit_scores(conn, ref_sid, suite, lang)
        if lang != "all" and not (a and b):
            return None  # the language is not in this pack (or unscored on a side): no verdict
        lnf, lmd = cal["noise_floor"].get(lang), cal["mdd"].get(lang)
        cl = _clusters_of(conn, [ref_sid, scorings[r]], suite, lang)
        pd = paired_bootstrap_delta(
            a,
            b,
            n=n_resamples,
            seed=seed + k,
            tolerance=unit_tolerance,
            clusters=_cover(cl, set(a) & set(b)),
        )
        da, db_ = disqualifier_tokens(disq[r]), disqualifier_tokens(disq[reference])
        v = verdict(pd.delta, pd.lo, pd.hi, lnf, lmd, da, db_, hdef.direction)
        text = sentence(
            v,
            names[r],
            names[reference],
            sdef.endpoint,
            hdef.label,
            hdef.fmt,
            pd.delta,
            pd.lo,
            pd.hi,
            lnf,
            lmd,
            da,
            db_,
            language=lang,
        )
        # Calibration caveats the pack records (session 139 P6 round 3): per-language verdicts rest on one
        # replicate pair; the known-worse arms show the size of drop the suite resolves.
        calibrated = not (lang != "all" and flags.get("lang_uncalibrated"))
        if not calibrated:
            text = text.rstrip(".") + ". Per-language reading: indicative only (not calibrated)."
        if lang == "all" and v == "no_difference" and "detects_at" in flags:
            text = (
                text.rstrip(".")
                + f". Calibration: a planted drop of about {flags['detects_at']:.1f} is detected."
            )
        floor_provisional = bool(flags.get("floor_provisional"))
        if floor_provisional and (lang == "all" or lnf is not None):
            text = (
                text.rstrip(".")
                + ". The noise floor is provisional: it was measured on an earlier pack's runs."
            )
        judged: int | None = None
        units: int | None = None
        if counts is not None:
            judged, units, note = _judged_note(a, b, counts[r][lang], counts[reference][lang])
            text += note
        out = {
            "verdict": v,
            "delta": pd.delta,
            "ci_lo": pd.lo,
            "ci_hi": pd.hi,
            "noise_floor": lnf,
            "mdd": lmd,
            "calibrated": calibrated,
            "judged": judged,
            "units": units,
            "sentence": text,
        }
        if floor_provisional and lnf is not None:
            out["noise_floor_provisional"] = True
        return out

    for r in others:
        overall = one_verdict(r, "all", 0)
        assert overall is not None
        by_language: dict[str, Any] = {}
        for li, lang in enumerate(LANGUAGES):
            got = one_verdict(r, lang, 11 + li)
            if got is not None:
                by_language[lang] = got
        verdicts.append({"run": r, "vs": reference, **overall, "by_language": by_language})
    results = {r: suite_results(conn, scorings[r], suite) for r in ids}
    metrics_out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for mdef in sdef.metrics:
        if not any(mdef.id in results[r]["metrics"] for r in ids):
            continue
        by_lang: dict[str, list[dict[str, Any]]] = {}
        for li, lang in enumerate(AGG_LANGUAGES):
            cells = [results[r]["metrics"].get(mdef.id, {}).get(lang, {}) for r in ids]
            vals = [c.get("value") for c in cells]
            if all(v is None for v in vals):
                continue
            best = _best_flags(vals, mdef.direction == "higher")
            rows: list[dict[str, Any]] = []
            for j, r in enumerate(ids):
                sig = False
                if r != reference and vals[j] is not None:
                    s = seed + 1 + 7 * li + 1000 * j
                    cl = _clusters_of(conn, [ref_sid, scorings[r]], suite, lang)
                    if mdef.id == sdef.headline:
                        a = unit_scores(conn, scorings[r], suite, lang)
                        b = unit_scores(conn, ref_sid, suite, lang)
                        sig = _paired_sig(dict(a), dict(b), sig_resamples, s, cl)
                    else:
                        a2 = _unit_metric_values(conn, scorings[r], suite, mdef.id, lang)
                        b2 = _unit_metric_values(conn, ref_sid, suite, mdef.id, lang)
                        sig = _paired_sig(a2, b2, sig_resamples, s, cl)
                rows.append(
                    {
                        "run": r,
                        "value": vals[j],
                        "ci_lo": cells[j].get("ci_lo"),
                        "ci_hi": cells[j].get("ci_hi"),
                        "best": best[j],
                        "sig_vs_ref": sig,
                    }
                )
            by_lang[lang] = rows
        metrics_out[mdef.id] = by_lang
    issues_diff: list[dict[str, Any]] = []
    for idef in sdef.issues:
        per_run = []
        for r in ids:
            row = next((i for i in results[r]["issues"] if i["issue_id"] == idef.id), None)
            per_run.append(
                {
                    "run": r,
                    "count": row["count"] if row else 0,
                    "rate": row["rates"].get("all", 0.0) if row else 0.0,
                    "_sev": row["severity"] if row else None,
                }
            )
        if all(p["count"] == 0 for p in per_run):
            continue
        ref_p = next(p for p in per_run if p["run"] == reference)
        sev = ref_p["_sev"] or next((p["_sev"] for p in per_run if p["_sev"]), idef.severity)
        change = _change(
            (ref_p["count"], ref_p["rate"]),
            [(p["count"], p["rate"]) for p in per_run if p["run"] != reference],
        )
        issues_diff.append(
            {
                "issue_id": idef.id,
                "severity": sev,
                "per_run": [{k: p[k] for k in ("run", "count", "rate")} for p in per_run],
                "change": change,
            }
        )
    langs: dict[str, str] = {}
    for r in ids:
        for row in conn.execute(
            "SELECT unit_id, language FROM item_results WHERE scoring_id = ? AND suite = ?",
            (scorings[r], suite),
        ):
            langs.setdefault(row["unit_id"], row["language"])
    items: list[dict[str, Any]] = []
    for u in sorted(langs):
        per = [{"run": r, "score": scores[r].get(u)} for r in ids]
        present = [p["score"] for p in per if p["score"] is not None]
        spread = (max(present) - min(present)) if present else 0.0
        items.append({"unit_id": u, "language": langs[u], "per_run": per, "spread": spread})
    items.sort(key=lambda x: (-x["spread"], x["unit_id"]))
    return {
        "verdicts": verdicts,
        "metrics": metrics_out,
        "issues_diff": issues_diff,
        "items": items[:TOP_ITEMS],
    }


__all__ = ["TOP_ITEMS", "compare", "run_summary"]
