"""The GO-packet cost estimator (plan §5 "GO packet"; lane DRIVER row 2).

Inputs:

1. a MEASURED per-call record of conversation turns, in either shape:

   * a convask driver run root (``records.jsonl`` + the gateway ledger ``ledger/``): calls are the ledger attempts
     joined to each turn by (purpose, window) (:func:`convask.score.join_ledger`);
   * the TURN/CONSOL rehearsal's recorder shape: a calls JSONL whose rows carry ``tag`` (one turn) and
     ``kind`` ``post`` / ``stream`` (other kinds — ``embed`` wrappers, ``heartbeat`` — are not calls), plus a turns
     JSONL whose rows map each ``tag`` to its ``turn_kind`` (``run_conv.py``'s ``<conv>.turns.jsonl``);

2. the frozen pack (its composition by ``expect_kind`` and its consolidations, :func:`pack_schema.composition`);
3. the multipliers: live arms, repeats (the main run + C4 repeats + known-better / known-worse calibration runs), the
   derived arms (judge cost only) and judge repeats.

Per turn kind it derives the mean calls, attempts, prompt / completion tokens (where the record has them; a stream
call carries none and is counted ``tokens_unknown``) and wall time per turn, by model. The cost:

* generating calls and tokens = Σ_kind per-turn(kind) × count(kind in the pack) × repeats, for the conv arm, plus
  consolidations × per-turn(consolidated); the isolation arm uses the single-shot per-ask record (kind
  ``single_shot``) when present, else the ``initial`` kind's (stated in the table);
* judge calls = the units :mod:`convask.score` builds (one call per unit: every answered turn per live arm, every
  follow-up per planted text arm, one interpretation per conv follow-up plus one per A4 raw-user-text follow-up of its
  types, one consolidate per document per arm; the deterministic planted arms judge nothing,
  :func:`judge_units_from_composition`) × repeats × (1 + judge repeats);
* wall time = Σ (count × measured per-turn wall) / width — the turn wall was measured on the live plane, so it is
  km-generate's own (dense) rate at the rehearsal's load, never a MoE figure; plus the km-generate completion rate
  (tokens / s over the non-stream calls that report tokens) for reference.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from convask import arms as AR
from convask.pack_schema import PackItem, composition, load_pack
from convask.score import join_ledger, ledger_rows, read_jsonl, unit_id

#: The fields summed per call.
_FIELDS = (
    "calls",
    "attempts",
    "prompt_tokens",
    "completion_tokens",
    "tokens_unknown",
    "latency_ms",
)


def _empty() -> dict[str, float]:
    return dict.fromkeys(_FIELDS, 0.0)


def per_kind_from_turns(turns: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``turns`` = [{kind, wall_ms, by_model: {model: {calls, attempts, prompt_tokens, ...}}}] -> per kind: turns,
    mean wall per turn, and per model the MEAN of each field per turn."""
    acc: dict[str, dict[str, Any]] = {}
    for t in turns:
        k = str(t["kind"])
        e = acc.setdefault(k, {"turns": 0, "wall_ms": 0.0, "by_model": defaultdict(_empty)})
        e["turns"] += 1
        e["wall_ms"] += float(t.get("wall_ms") or 0.0)
        for m, f in (t.get("by_model") or {}).items():
            for fld in _FIELDS:
                e["by_model"][m][fld] += float(f.get(fld) or 0.0)
    out: dict[str, Any] = {}
    for k, e in sorted(acc.items()):
        n = e["turns"]
        out[k] = {
            "turns_measured": n,
            "wall_ms_per_turn": e["wall_ms"] / n,
            "per_turn_by_model": {
                m: {fld: v / n for fld, v in f.items()} for m, f in sorted(e["by_model"].items())
            },
        }
    return out


def turns_from_run(root: Path) -> list[dict[str, Any]]:
    """A convask run root -> per-turn rows (kind = arm-qualified: conv turns by turn_kind, isolation = single_shot)."""
    records = read_jsonl(root / "records.jsonl")
    lj = join_ledger(records, ledger_rows(root / "ledger"))
    out = []
    for r in records:
        if r.get("type") != "turn" or not r.get("ok"):
            continue
        j = lj.get(f"{r['arm']}|{unit_id(r['item_id'], int(r['repeat']), r['turn'])}") or {
            "by_model": {}
        }
        kind = "single_shot" if r["arm"] == AR.ARM_ISOLATION else str(r.get("turn_kind"))
        out.append({"kind": kind, "wall_ms": r.get("wall_ms"), "by_model": j["by_model"]})
    return out


def turns_from_recorder(
    calls: Sequence[Mapping[str, Any]], turns: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The rehearsal recorder shape (module doc) -> per-turn rows. A turn row without ``turn_kind`` (a failed turn)
    is skipped; its calls are not costed."""
    kind_of = {
        str(t["tag"]): str(t["turn_kind"]) for t in turns if t.get("tag") and t.get("turn_kind")
    }
    wall_of = {str(t["tag"]): float(t.get("wall_s") or 0.0) * 1000.0 for t in turns if t.get("tag")}
    by_tag: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(_empty))
    for c in calls:
        tag = c.get("tag")
        if tag is None or c.get("kind") not in ("post", "stream") or str(tag) not in kind_of:
            continue
        m = by_tag[str(tag)][str(c.get("model"))]
        m["calls"] += 1
        m["attempts"] += 1
        m["latency_ms"] += float(c.get("wall_ms") or 0.0)
        pt, ct = c.get("prompt_tokens"), c.get("completion_tokens")
        if pt is None and ct is None:
            m["tokens_unknown"] += 1
        m["prompt_tokens"] += float(pt or 0)
        m["completion_tokens"] += float(ct or 0)
    return [
        {"kind": kind_of[t], "wall_ms": wall_of.get(t), "by_model": dict(by_tag.get(t, {}))}
        for t in kind_of
    ]


def judge_units_from_composition(
    comp: Mapping[str, Any], live_arms: Sequence[str], derived_arms: Sequence[str]
) -> dict[str, int]:
    """The units :func:`convask.score.build_units` judges for ONE run, from a pack composition
    (:func:`pack_schema.composition` keys ``turns``, ``follow_up_turns``, ``by_follow_up_type``, ``consolidations``):

    * ``answer`` = every turn per live arm + per ``text`` derived arm in follow-up scope, its follow-ups (all of them,
      or only the follow-up types of :data:`convask.arms.DERIVED_TYPES`);
    * ``interpretation`` = one per conv follow-up + per ``interpretation`` derived arm, its in-type follow-ups (A4);
    * ``consolidate`` = per consolidation, one for conv + one per ``text`` derived arm in consolidation scope (an arm of
      :data:`convask.arms.NEEDS_CORRECTION`, B3's planted-ignored-correction, only per consolidation that carries a
      correction: composition key ``consolidations_with_corrections``, else ``corrections`` as an upper bound);
    * a ``deterministic`` derived arm judges nothing (0 units).

    Interpretation, consolidate and derived units are built from the conv arm only (none without it)."""
    turns = int(comp["turns"])
    follow = int(comp["follow_up_turns"])
    cons = int(comp["consolidations"])
    by_type = {str(k): int(v) for k, v in (comp.get("by_follow_up_type") or {}).items()}

    def followups(arm: str) -> int:
        types = AR.DERIVED_TYPES.get(arm)
        return follow if types is None else sum(by_type.get(t, 0) for t in types)

    ans_fu = sum(
        followups(d)
        for d in derived_arms
        if AR.DERIVED_UNIT[d] == "text" and "followup" in AR.DERIVED_SCOPE[d]
    )
    interp_fu = sum(
        followups(d)
        for d in derived_arms
        if AR.DERIVED_UNIT[d] == "interpretation" and "followup" in AR.DERIVED_SCOPE[d]
    )
    with_corr = int(comp.get("consolidations_with_corrections", comp.get("corrections", 0)))
    planted_co = sum(
        (with_corr if d in AR.NEEDS_CORRECTION else cons)
        for d in derived_arms
        if AR.DERIVED_UNIT[d] == "text" and "consolidated" in AR.DERIVED_SCOPE[d]
    )
    conv = AR.ARM_CONV in live_arms
    return {
        "answer": turns * len(live_arms) + (ans_fu if conv else 0),
        "interpretation": (follow + interp_fu) if conv else 0,
        "consolidate": (cons + planted_co) if conv else 0,
    }


def judge_units_per_run(
    items: Sequence[PackItem], live_arms: Sequence[str], derived_arms: Sequence[str]
) -> dict[str, int]:
    """The units :func:`convask.score.build_units` judges for ONE run of the pack (all turns applicable)."""
    return judge_units_from_composition(composition(items), live_arms, derived_arms)


def estimate(
    per_kind: Mapping[str, Any],
    items: Sequence[PackItem],
    *,
    live_arms: Sequence[str],
    derived_arms: Sequence[str],
    repeats: int,
    judge_repeats: int,
    width: int,
    judge_tokens_per_call: tuple[float, float] | None = None,
) -> dict[str, Any]:
    comp = composition(items)
    notes: list[str] = []
    rows: list[dict[str, Any]] = []
    missing: list[str] = []

    def add(arm: str, kind: str, count: int, source_kind: str) -> None:
        pk = per_kind.get(source_kind)
        if pk is None:
            missing.append(f"{arm}:{source_kind}")
            return
        totals = {fld: 0.0 for fld in _FIELDS}
        by_model: dict[str, dict[str, float]] = {}
        for m, f in pk["per_turn_by_model"].items():
            by_model[m] = {fld: f[fld] * count * repeats for fld in _FIELDS}
            for fld in _FIELDS:
                totals[fld] += by_model[m][fld]
        rows.append(
            {
                "arm": arm,
                "kind": kind,
                "measured_as": source_kind,
                "pack_count": count,
                "repeats": repeats,
                "turns": count * repeats,
                "wall_ms": pk["wall_ms_per_turn"] * count * repeats,
                "by_model": by_model,
                **totals,
            }
        )

    if AR.ARM_CONV in live_arms:
        for kind, n in comp["by_expect_kind"].items():
            add(AR.ARM_CONV, kind, int(n), kind)
        if comp["consolidations"]:
            add(AR.ARM_CONV, "consolidated", int(comp["consolidations"]), "consolidated")
    if AR.ARM_ISOLATION in live_arms:
        src = "single_shot" if "single_shot" in per_kind else "initial"
        if src == "initial":
            notes.append(
                "isolation per-ask figures taken from the conv arm's initial turns (no single-shot record)"
            )
        add(AR.ARM_ISOLATION, "single_shot", int(comp["turns"]), src)
    ju = judge_units_per_run(items, live_arms, derived_arms)
    judge_calls = sum(ju.values()) * repeats * (1 + judge_repeats)
    gen_total = {fld: sum(r[fld] for r in rows) for fld in _FIELDS}
    by_model_total: dict[str, dict[str, float]] = defaultdict(_empty)
    for r in rows:
        for m, f in r["by_model"].items():
            for fld in _FIELDS:
                by_model_total[m][fld] += f[fld]
    wall_s = sum(r["wall_ms"] for r in rows) / 1000.0 / max(1, width)
    rate = _generate_rate(per_kind)
    out: dict[str, Any] = {
        "composition": comp,
        "multipliers": {
            "live_arms": list(live_arms),
            "derived_arms": list(derived_arms),
            "repeats": repeats,
            "judge_repeats": judge_repeats,
            "width": width,
        },
        "rows": rows,
        "generating_total": gen_total,
        "by_model_total": dict(sorted(by_model_total.items())),
        "judge_units_per_run": ju,
        "judge_calls": judge_calls,
        "wall_hours_at_width": wall_s / 3600.0,
        "km_generate_completion_tok_per_s": rate,
        "missing_kinds": missing,
        "notes": notes,
    }
    if judge_tokens_per_call is not None:
        out["judge_tokens"] = {
            "prompt": judge_calls * judge_tokens_per_call[0],
            "completion": judge_calls * judge_tokens_per_call[1],
        }
    return out


def _generate_rate(per_kind: Mapping[str, Any]) -> float | None:
    tok = ms = 0.0
    for pk in per_kind.values():
        f = pk["per_turn_by_model"].get("km-generate")
        if not f:
            continue
        known_calls = f["calls"] - f["tokens_unknown"]
        if known_calls <= 0 or f["calls"] <= 0:
            continue
        share = known_calls / f["calls"]
        tok += f["completion_tokens"] * pk["turns_measured"]
        ms += f["latency_ms"] * share * pk["turns_measured"]
    return tok / (ms / 1000.0) if ms > 0 and tok > 0 else None


def table(est: Mapping[str, Any]) -> str:
    """The GO packet's cost table (plain text)."""
    lines = [
        "arm           kind          measured_as   pack_n  rep   turns    calls   prompt_tok  compl_tok  tok_unknown  wall_h"
    ]
    for r in est["rows"]:
        lines.append(
            f"{r['arm']:<13} {r['kind']:<13} {r['measured_as']:<13} {r['pack_count']:>6} {r['repeats']:>4} "
            f"{r['turns']:>7} {r['calls']:>8.0f} {r['prompt_tokens']:>12.0f} {r['completion_tokens']:>10.0f} "
            f"{r['tokens_unknown']:>12.0f} {r['wall_ms'] / 3.6e6:>7.2f}"
        )
    g = est["generating_total"]
    lines.append(
        f"TOTAL generating calls {g['calls']:.0f}; prompt tokens {g['prompt_tokens']:.0f}; completion tokens "
        f"{g['completion_tokens']:.0f}; calls without token counts {g['tokens_unknown']:.0f}"
    )
    for m, f in est["by_model_total"].items():
        lines.append(
            f"  {m}: calls {f['calls']:.0f}, prompt {f['prompt_tokens']:.0f}, completion {f['completion_tokens']:.0f}"
        )
    lines.append(f"JUDGE calls {est['judge_calls']} (per run {est['judge_units_per_run']})")
    if "judge_tokens" in est:
        lines.append(
            f"  judge tokens prompt {est['judge_tokens']['prompt']:.0f}, completion {est['judge_tokens']['completion']:.0f}"
        )
    lines.append(
        f"WALL {est['wall_hours_at_width']:.2f} h at width {est['multipliers']['width']} (measured turn walls)"
    )
    rate = est["km_generate_completion_tok_per_s"]
    lines.append(
        "km-generate completion rate "
        + (f"{rate:.1f} tok/s" if rate else "not measurable from this record")
    )
    for n in est["notes"]:
        lines.append(f"NOTE {n}")
    if est["missing_kinds"]:
        lines.append(f"MISSING (no measured turn of this kind; not costed): {est['missing_kinds']}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="convask GO-packet cost estimator")
    ap.add_argument("--pack", type=Path, required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--run-root", type=Path, help="a convask driver run root (records + ledger)")
    src.add_argument(
        "--recorder-calls",
        type=Path,
        help="rehearsal recorder calls JSONL (needs --recorder-turns)",
    )
    ap.add_argument("--recorder-turns", type=Path, nargs="*", default=[])
    ap.add_argument("--live-arms", default="conv,isolation")
    ap.add_argument("--derived-arms", default=",".join(AR.DERIVED_ARMS))
    ap.add_argument(
        "--repeats", type=int, default=1, help="main run + C4 repeats + calibration runs"
    )
    ap.add_argument("--judge-repeats", type=int, default=0)
    ap.add_argument("--width", type=int, required=True)
    ap.add_argument(
        "--judge-tokens",
        default="",
        help="mean prompt,completion tokens per judge call (from a canary)",
    )
    ap.add_argument("--json", type=Path, default=None)
    a = ap.parse_args(argv)
    if a.run_root:
        turns = turns_from_run(a.run_root)
    else:
        rec_turns: list[dict[str, Any]] = []
        for p in a.recorder_turns:
            rec_turns.extend(read_jsonl(p))
        turns = turns_from_recorder(read_jsonl(a.recorder_calls), rec_turns)
    jt = tuple(float(x) for x in a.judge_tokens.split(",")) if a.judge_tokens else None
    est = estimate(
        per_kind_from_turns(turns),
        load_pack(a.pack),
        live_arms=[x for x in a.live_arms.split(",") if x],
        derived_arms=[x for x in a.derived_arms.split(",") if x],
        repeats=a.repeats,
        judge_repeats=a.judge_repeats,
        width=a.width,
        judge_tokens_per_call=(jt[0], jt[1]) if jt and len(jt) == 2 else None,
    )
    print(table(est))
    if a.json:
        a.json.write_text(json.dumps(est, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return 1 if est["missing_kinds"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
