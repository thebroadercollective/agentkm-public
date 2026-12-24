"""The reading: the whole verdict rule applied to one run's text-free captures.

``build_reading`` is a pure function of the pack, the captures, the frozen bars and the run's voids, so a capture
re-scored later gives the same reading byte for byte (its ``digest``). Three outcomes:

* ``PASS``        the pooled recall at the production stop over the decision chunks is at or above its bar by BOTH
                  legs of the rule (one assertion per fact, wide spans by island since card r3; one span island per fact — ``match``);
* ``FAIL``        either leg is below its bar;
* ``NO READING``  the run cannot be read: a void from the driver's stop rule, a unit that failed or is missing, a
                  decision chunk the run did not cover, or bars frozen on another pack. A void is never a low recall.

Everything else in the document — the per-pass curve, the chunk classes, the languages, each replicate's own verdict
— is report-only.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from passrecall import score, verdict
from passrecall.pack import CHUNK_CLASSES, Pack

__all__ = ["SCHEMA", "build_reading", "render"]

SCHEMA = "passrecall-reading-v3"  # v3 = card r3b: the whole rule with the count without wide spans


def build_reading(
    pack: Pack,
    units: Sequence[Mapping[str, Any]],
    bars: verdict.Bars,
    *,
    voids: Sequence[str],
    replicates: int,
    item_ids: Sequence[str] | None = None,
    run: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The reading document. ``item_ids`` = the items the run was declared over (default: the whole pack)."""
    all_voids = list(voids)
    if bars.pack_sha256 != pack.sha256:
        all_voids.append(
            f"the bars were frozen on pack {bars.pack_sha256[:12]}, this pack is {pack.sha256[:12]}"
        )
    declared = sorted(item_ids) if item_ids is not None else sorted(it.item_id for it in pack.items)
    have = {(str(u["item_id"]), int(u["replicate"])) for u in units}
    missing = [f"{i}#{r}" for i in declared for r in range(1, replicates + 1) if (i, r) not in have]
    if missing:
        all_voids.append(
            f"{len(missing)} declared unit(s) missing from the capture: {', '.join(missing[:6])}"
        )
    for u in units:
        if u.get("error_class"):
            msg = f"unit {u['item_id']}#{u['replicate']} failed: {u['error_class']}"
            if msg not in all_voids:
                all_voids.append(msg)
    chunk_item = {c.chunk_id: it.item_id for it in pack.items for c in it.chunks}
    uncovered = sorted({c for c in bars.decision_chunks if chunk_item.get(c) not in declared})
    if uncovered:
        all_voids.append(
            f"{len(uncovered)} decision chunk(s) lie outside the items this run was declared over"
        )

    good_units = [u for u in units if not u.get("error_class") and str(u["item_id"]) in declared]
    observed = [int(u["n_passes"]) for u in good_units if isinstance(u.get("n_passes"), int)]
    max_pass = max([bars.max_pass, *observed])
    rows: list[score.ChunkRow] = []
    for u in sorted(good_units, key=lambda u: (str(u["item_id"]), int(u["replicate"]))):
        rows.extend(
            score.score_unit(pack.item(str(u["item_id"])), u, max_pass=max_pass, theta=bars.theta)
        )
    dset = set(bars.decision_chunks)
    pooled = score.pool(rows, chunk_ids=dset)
    matched, facts, r_stop = verdict.stop_recall(rows, dset)
    matched_isl, _, r_stop_isl = verdict.stop_recall(rows, dset, islands=True)
    matched_nar, _, r_stop_nar = verdict.stop_recall(rows, dset, narrow=True)

    def _rule(r: float | None, ri: float | None, rn: float | None, voids: Sequence[str]) -> str:
        return verdict.decide_rule(
            r, bars.bar, ri, bars.bar_islands, rn, bars.bar_narrow, bars.narrow_branch, voids
        )

    has_base = len(pooled["recall"]) >= bars.base_pass
    base_recall = pooled["recall"][bars.base_pass - 1] if has_base else None
    base_recall_isl = pooled["recall_islands"][bars.base_pass - 1] if has_base else None
    per_replicate = []
    for r in range(1, replicates + 1):
        rr = [x for x in rows if x.replicate == r]
        m, f, rs = verdict.stop_recall(rr, dset)
        mi, _, rsi = verdict.stop_recall(rr, dset, islands=True)
        rsn = verdict.stop_recall(rr, dset, narrow=True)[2]
        per_replicate.append(
            {
                "replicate": r,
                "matched": m,
                "matched_islands": mi,
                "facts": f,
                "r_stop": rs,
                "r_stop_islands": rsi,
                "r_stop_narrow": rsn,
                "verdict": _rule(rs, rsi, rsn, []),
            }
        )
    executions = [rec for u in good_units for rec in (u.get("pass_records") or [])]
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "pack_sha256": pack.sha256,
        "calibration_sha256": bars.calibration_sha256,
        # what the SERVE did to this run: after the canary these read as missed facts, so they stand by the verdict
        "serve": {
            "pass_executions": len(executions),
            "invalid_pass_executions": sum(1 for rec in executions if rec.get("invalid_pass")),
            "truncation_failures": sum(
                int(rec.get("truncation_failures") or 0) for rec in executions
            ),
            "decision_chunk_rows_without_payload": pooled["chunks_without_payload"],
        },
        "bars": {
            "theta": bars.theta,
            "recovery_fraction": bars.recovery_fraction,
            "max_pass": bars.max_pass,
            "base_pass": bars.base_pass,
            "r_bad": bars.r_bad,
            "ceiling": bars.ceiling,
            "bar": bars.bar,
            "r_bad_islands": bars.r_bad_islands,
            "ceiling_islands": bars.ceiling_islands,
            "bar_islands": bars.bar_islands,
            "r_bad_narrow": bars.r_bad_narrow,
            "ceiling_narrow": bars.ceiling_narrow,
            "bar_narrow": bars.bar_narrow,
            "narrow_branch": bars.narrow_branch,
            "decision_chunks": len(bars.decision_chunks),
        },
        "units": len(good_units),
        "units_declared": len(declared) * replicates,
        "replicates_declared": replicates,
        "curve_passes": max_pass,
        "decision": {
            "chunks": pooled["chunks"],
            "chunks_without_payload": pooled["chunks_without_payload"],
            "facts": facts,
            "matched_at_stop": matched,
            "r_stop": r_stop,
            "recall_per_pass": pooled["recall"],
            "matched_per_pass": pooled["matched"],
            "assertions_per_pass": pooled["assertions"],
            "recovery": verdict.recovery(r_stop, bars.r_bad, bars.ceiling),
            "matched_at_stop_islands": matched_isl,
            "r_stop_islands": r_stop_isl,
            "recall_per_pass_islands": pooled["recall_islands"],
            "matched_per_pass_islands": pooled["matched_islands"],
            "islands_per_pass": pooled["islands"],
            "recovery_islands": verdict.recovery(
                r_stop_isl, bars.r_bad_islands, bars.ceiling_islands
            ),
            # how much of the assertion leg's credit at the stop needs a span covering two or more anchors
            "matched_at_stop_without_wide_spans": (
                pooled["matched_narrow"][-1] if pooled["matched_narrow"] else 0
            ),
            "wide_claims": pooled["wide_claims"],
            "r_stop_narrow": r_stop_nar,
            "matched_at_stop_narrow": matched_nar,
        },
        # report-only: does this run's own level after the base pass reproduce the stored level the bar was frozen on?
        "lead_check": {
            "base_pass": bars.base_pass,
            "stored_r_base": bars.r_bad,
            "fresh_r_base": base_recall,
            "difference": (base_recall - bars.r_bad) if base_recall is not None else None,
            "stored_r_base_islands": bars.r_bad_islands,
            "fresh_r_base_islands": base_recall_isl,
            "difference_islands": (
                (base_recall_isl - bars.r_bad_islands) if base_recall_isl is not None else None
            ),
        },
        "replicates": per_replicate,
        "rerun_same_verdict": len({p["verdict"] for p in per_replicate}) == 1,
        "all_chunks": score.pool(rows),
        "by_class": {c: score.pool(rows, cls=c) for c in CHUNK_CLASSES if c != "empty"},
        "by_language": {
            lang: score.pool(rows, language=lang) for lang in sorted({r.language for r in rows})
        },
        "passes_run": dict(sorted(Counter(str(n) for n in observed).items())),
        "stop_reasons": dict(
            sorted(Counter(str(u.get("stop_reason")) for u in good_units).items())
        ),
        "voids": all_voids,
        "verdict": _rule(r_stop, r_stop_isl, r_stop_nar, all_voids),
        # report-only branch (card section 2): a PASS short of bar_narrow goes to the owner in these fixed words
        "carried_by_wide_spans": bars.narrow_branch == "report-only"
        and r_stop_nar is not None
        and r_stop_nar < bars.bar_narrow,
    }
    doc["digest"] = hashlib.sha256(
        json.dumps(doc, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    if run is not None:
        doc["run"] = dict(run)  # timestamps and identities: recorded, outside the digest
    return doc


def _f(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.4f}"


def render(doc: Mapping[str, Any]) -> str:
    """Key lines of a reading (every lead unique in the file)."""
    d, b = doc["decision"], doc["bars"]
    if doc["verdict"] == "NO READING":
        head = f"passrecall reading verdict: NO READING ({len(doc['voids'])} void(s); no recall is reported as a verdict)"
    else:
        word = doc["verdict"]
        if word == "PASS" and doc.get("carried_by_wide_spans"):
            word = "PASS, carried by wide spans"
        head = (
            f"passrecall reading verdict: {word} (R_stop {_f(d['r_stop'])} against bar {_f(b['bar'])}, "
            f"recovery {_f(d['recovery'])} of the facts missed at the stored two-pass level {_f(b['r_bad'])}; "
            f"island leg {_f(d['r_stop_islands'])} against bar {_f(b['bar_islands'])}, recovery "
            f"{_f(d['recovery_islands'])} from {_f(b['r_bad_islands'])}; both legs must reach their bar; without wide "
            f"spans {_f(d['r_stop_narrow'])} against {_f(b['bar_narrow'])}, branch {b['narrow_branch']})"
        )
    sv = doc["serve"]
    ledger = (doc.get("run") or {}).get("ledger") or {}
    truncated = (
        f"{ledger['extract_truncated']} of {ledger['extract_calls']} extract calls truncated"
        if "extract_calls" in ledger
        else "extract calls truncated: not recorded (no call ledger with this capture)"
    )
    lines = [
        head,
        f"passrecall reading serve health: {truncated}; {sv['invalid_pass_executions']} of "
        f"{sv['pass_executions']} round executions invalid; {sv['truncation_failures']} truncation failures; "
        f"{sv['decision_chunk_rows_without_payload']} decision chunk rows without a payload — each of these reads "
        "as missed facts",
        "passrecall reading calls per engine: "
        + (json.dumps(ledger["by_endpoint"]) if "by_endpoint" in ledger else "not recorded"),
        f"passrecall reading pack: {doc['pack_sha256']}",
        f"passrecall reading calibration: {doc['calibration_sha256'] or 'n/a'}",
        f"passrecall reading units: {doc['units']} of {doc['units_declared']} declared "
        f"({doc['replicates_declared']} replicates)",
        f"passrecall reading decision set: {d['chunks']} chunk rows, {d['facts']} facts, "
        f"{d['matched_at_stop']} covered at the stop, {d['chunks_without_payload']} chunk rows without a payload",
        f"passrecall reading recall per pass (decision set): {' '.join(_f(x) for x in d['recall_per_pass'])}",
        f"passrecall reading assertions per pass (decision set): {' '.join(str(x) for x in d['assertions_per_pass'])}",
        "passrecall reading island recall per pass (decision set): "
        + " ".join(_f(x) for x in d["recall_per_pass_islands"]),
        f"passrecall reading span islands per pass (decision set): {' '.join(str(x) for x in d['islands_per_pass'])}",
        f"passrecall reading wide-span credit: {d['matched_at_stop'] - d['matched_at_stop_without_wide_spans']} of "
        f"the {d['matched_at_stop']} facts credited at the stop rest on a span that covers two or more anchors "
        f"({d['wide_claims']} such claims)",
    ]
    lc = doc["lead_check"]
    lines.append(
        f"passrecall reading lead check (report-only): recall after pass {lc['base_pass']} is "
        f"{_f(lc['fresh_r_base'])} in this run, {_f(lc['stored_r_base'])} in the stored run the bar was frozen on "
        f"(difference {_f(lc['difference'])}); island leg {_f(lc['fresh_r_base_islands'])} against "
        f"{_f(lc['stored_r_base_islands'])} (difference {_f(lc['difference_islands'])})"
    )
    for p in doc["replicates"]:
        lines.append(
            f"passrecall reading replicate {p['replicate']}: R_stop {_f(p['r_stop'])} "
            f"({p['matched']} of {p['facts']}), island leg {_f(p['r_stop_islands'])} "
            f"({p['matched_islands']} of {p['facts']}) -> {p['verdict']} on its own"
        )
    lines.append(
        "passrecall reading rerun: every replicate gives the same verdict on its own: "
        + ("yes" if doc["rerun_same_verdict"] else "no")
    )
    a = doc["all_chunks"]
    lines.append(
        f"passrecall reading all scored chunks (report-only): facts {a['facts']} recall per pass "
        f"{' '.join(_f(x) for x in a['recall'])}"
    )
    for cls, p in doc["by_class"].items():
        lines.append(
            f"passrecall reading class {cls} (report-only): chunk rows {p['chunks']} facts {p['facts']} recall per "
            f"pass {' '.join(_f(x) for x in p['recall'])}"
        )
    for lang, p in doc["by_language"].items():
        lines.append(
            f"passrecall reading language {lang} (report-only): facts {p['facts']} recall per pass "
            f"{' '.join(_f(x) for x in p['recall'])}"
        )
    lines.append(
        f"passrecall reading passes run (units by valid passes): {json.dumps(doc['passes_run'])}"
    )
    lines.append(f"passrecall reading stop reasons: {json.dumps(doc['stop_reasons'])}")
    for i, v in enumerate(doc["voids"], 1):
        lines.append(f"passrecall reading void {i}: {v}")
    lines.append(f"passrecall reading digest: {doc['digest']}")
    return "\n".join(lines) + "\n"
