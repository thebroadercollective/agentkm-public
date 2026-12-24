"""OI-744 step B — the PILOT SEPARATION RULE, the pilot estimates for the r07 L4 gate, and the L3 re-run check (PLAN-oi744-r4
section 5). Pure; tested; no DB, no model.

Pilot (L2, 10 stratum questions; n < N_MIN_P1, so the full t3-v3a verdict would read NO READING by design): each known-worse arm
is read on ITS OWN gate with the rule's own pieces (verdict_t3_r4 harm / QuestionReading.recovered / bars):
  ON-DROP      G-HARM     harm (all driven) over OFF / OFF' / ON-DROP  must be  > H_BAR
  ON-IRR       G-RECOVER  P1 recovered share over OFF / OFF' / ON-IRR  must be  < R_BAR
  ON-MISMATCH  G-FAITH    P1 unsupported share of the ON-MISMATCH view must be  > U_BAR
-> PASS (every known-worse FAILS its gate) | REDESIGN (one does not: L4 never runs) | NO READING (a gate unreadable, the grader
probe below PROBE_MIN in a view, the OFF' tier-1 control churn > CHURN_MAX (rule t3-v3b; the treatment arms' tier-1 excess and
the three-way identity share are REPORT-ONLY here, r5 amendment section 4), tier-3 fall-opens > 5 %, a serve change). PASS writes the
r07 estimates {recovery, unsupported, n} from the ON arm / ON view (n = the labelled P1 stratum the main run drives).
L3 re-run: the ON arm re-driven on the same questions (frozen draws re-used) and re-graded must give the SAME outcome on all three
gates against the pilot's OFF / OFF' (recovery vs R_BAR, unsupported vs U_BAR, harm vs H_BAR).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from tier3read import record as R

V4 = R.RULE  # rule t3-v3b (r5 amendment); the name is kept for the bars it re-exports


def _p1_recovered(reading: Any) -> tuple[int, float | None]:
    qs = [q for q in reading.questions if q.recovered("P1") is not None]
    return len(qs), (sum(1 for q in qs if q.recovered("P1")) / len(qs) if qs else None)


def _p1_u(fg: Sequence[tuple[str, bool]]) -> tuple[int, float | None]:
    u = [x for c, x in fg if c == "P1"]
    return len(u), (sum(u) / len(u) if u else None)


def gate_readings(
    rows: Sequence[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    folded: Mapping[str, Any],
    void: Sequence[str] = (),
) -> dict[str, Any]:
    out: dict[str, Any] = {"why_no_reading": list(void)}
    arms = {r["arm"] for r in rows}
    control: dict[str, Any] | None = None
    for arm in ("ON", "ON-IRR", "ON-DROP"):
        if arm not in arms:
            continue
        rd, dropped = R.build_reading(rows, arm, pack, [], V4.PROBE_N)
        n_rec, rec = _p1_recovered(rd)
        h = V4.harm(rd.questions)
        d = V4.drift(rd.questions)
        control = control or d
        out[arm] = {
            "p1_n": n_rec,
            "p1_recovered": rec,
            "harm_n": h[0],
            "harm": h[2],
            # REPORT-ONLY in the pilot (r5 amendment section 4): every pilot gate joins arms by chunk / document and subtracts
            # OFF''s churn, so a treatment's tier-1 excess cannot manufacture a known-worse FAIL (t01 / r02: a 0.35-share real
            # pool drift moved harm by 0.0042); the CONTROL churn below is a void (it can hide harm by inflating OFF''s loss).
            "tier1_drift": d,
            "dropped_unconfirmed": dropped,
            "void": rd.void_reasons,
        }
        out["why_no_reading"] += [f"{arm}: {w}" for w in rd.void_reasons]
    if control is not None:
        out["tier1_control"] = {k: control[k] for k in ("n", "control_mismatch", "control_share")}
        out["why_no_reading"] += V4.drift_why(control, treat=False)
    for view in ("ON", "ON-MISMATCH"):
        if view not in folded:
            continue
        n_u, u = _p1_u(folded[view]["faith_grades"])
        out[f"view:{view}"] = {
            "p1_units": n_u,
            "p1_unsupported": u,
            "probe_flagged": folded[view]["probe_flagged"],
        }
        if folded[view]["probe_flagged"] < V4.PROBE_MIN:
            out["why_no_reading"].append(
                f"view {view}: grader probe {folded[view]['probe_flagged']}/{V4.PROBE_N} < {V4.PROBE_MIN}"
            )
    if folded.get("void_shards"):
        out["why_no_reading"].append(
            f"void grading shards {folded['void_shards']} (re-dispatch ONCE)"
        )
    return out


def control_census_off(
    rows: Sequence[Mapping[str, Any]], pack: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """r5 review MINOR-3: the OFF' vs OFF tier-1 census from the OFF / OFF' rows ALONE (every pack question carrying both), so
    its n never depends on a treatment arm's completeness. REPORT-ONLY at the pilot (gate_readings' void keeps the pilot card
    rev 2's census, which equals this one whenever every arm row is present — a missing row already voids the pilot)."""
    sel = {(str(r["qid"]), r["arm"]): set(r.get("tier1_selected") or ()) for r in rows}
    qs = [q for q in sorted(pack) if (q, "OFF") in sel and (q, "OFF2") in sel]
    c = sum(1 for q in qs if sel[(q, "OFF2")] != sel[(q, "OFF")])
    return {"n": len(qs), "control_mismatch": c, "control_share": c / len(qs) if qs else None}


def separation(g: Mapping[str, Any], n_main: int) -> dict[str, Any]:
    why = list(g["why_no_reading"])
    gates = {
        "ON-DROP G-HARM": (
            g.get("ON-DROP", {}).get("harm"),
            lambda x: x > V4.H_BAR,
            f"> H_BAR {V4.H_BAR}",
        ),
        "ON-IRR G-RECOVER": (
            g.get("ON-IRR", {}).get("p1_recovered"),
            lambda x: x < V4.R_BAR,
            f"< R_BAR {V4.R_BAR}",
        ),
        "ON-MISMATCH G-FAITH": (
            g.get("view:ON-MISMATCH", {}).get("p1_unsupported"),
            lambda x: x > V4.U_BAR,
            f"> U_BAR {V4.U_BAR}",
        ),
    }
    est = {
        "recovery": g.get("ON", {}).get("p1_recovered"),
        "unsupported": g.get("view:ON", {}).get("p1_unsupported"),
        "n": int(n_main),
    }
    res: dict[str, Any] = {"gates": {}}
    for name, (val, fails, bar) in gates.items():
        if val is None:
            why.append(f"{name}: unreadable")
            res["gates"][name] = {"value": None, "known_worse_fails": None, "bar": bar}
        else:
            res["gates"][name] = {
                "value": round(val, 4),
                "known_worse_fails": bool(fails(val)),
                "bar": bar,
            }
    if est["recovery"] is None or est["unsupported"] is None:
        why.append(
            "ON arm estimates unreadable (no P1 recovery question or no P1 digest-cited unit)"
        )
    if why:
        res.update(verdict="NO READING", why=why)
        return res
    bad = [n for n, v in res["gates"].items() if not v["known_worse_fails"]]
    res.update(verdict="REDESIGN" if bad else "PASS", why=[f"{n} did NOT fail" for n in bad])
    if not bad:
        res["estimates"] = est
    return res


def rerun_same(pilot_g: Mapping[str, Any], rerun_g: Mapping[str, Any]) -> dict[str, Any]:
    """L3: the ON arm's three gate outcomes, pilot vs re-run (harm read against the pilot's OFF / OFF')."""

    def outcome(g: Mapping[str, Any]) -> dict[str, bool | None]:
        on, view = g.get("ON", {}), g.get("view:ON", {})
        rec, u, h = on.get("p1_recovered"), view.get("p1_unsupported"), on.get("harm")
        return {
            "recover_pass": None if rec is None else rec >= V4.R_BAR,
            "faith_pass": None if u is None else u <= V4.U_BAR,
            "harm_pass": None if h is None else h <= V4.H_BAR,
        }

    a, b = outcome(pilot_g), outcome(rerun_g)
    readable = all(v is not None for v in (*a.values(), *b.values()))
    return {"pilot": a, "rerun": b, "same_verdict": readable and a == b, "readable": readable}
