"""Canary packs for the OI-380 certification (PLAN rev 1.1 row 1 "Canaries", row 2h).

Two kinds (fold MAJOR-1):

* REAL canaries — pilot tensions (real in-scope same-script items, real poles, real canon windows) whose two
  independent Fable passes agree; ≥ ``per_cell`` known-genuine and ≥ ``per_cell`` known-spurious per in-scope
  cell the pilot supplies (same-doc and cross-doc both represented where possible). Their labels are
  PROVISIONAL until the owner spot-check confirms them; every canary criterion is re-read over the
  owner-confirmed ones only.
* GOLD FLOOR — the synthetic contradiction gold (eval/gold/contradiction/pairs.jsonl): the 12 known-GENUINE
  pairs (hard 5, requirement_gap 3, governance 2, bounds_anomaly 2 → ttype ``hard``) and a seeded 20 of the
  44 ``none`` pairs as known-SPURIOUS, each assigned ttype ``semantic_advisory`` (a ``none`` pair has no
  minted type; the assignment is recorded per item). Distinguishable by form (cross-document, synthetic
  entities, no canon window) — WEAK evidence, reported separately, never the only reading.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tension_cert.draw import cell_key, cell_of, in_scope, substratum

GENUINE_EXPECTED = ("hard", "requirement_gap", "governance", "bounds_anomaly")
TTYPE_FOR_EXPECTED = {"bounds_anomaly": "hard", "none": "semantic_advisory"}


def _lang_of_doc(doc: str) -> str:
    stem = Path(doc).stem
    return stem.rsplit("-", 1)[-1] if "-" in stem and len(stem.rsplit("-", 1)[-1]) == 2 else "en"


def _pole(pair_id: str, side: str, row: Mapping[str, Any]) -> dict[str, Any]:
    c = row["claim"]
    return {
        "claim_id": f"floor-{pair_id}-{side}",
        "entity_name": c.get("entity_surface") or "",
        "attribute": c.get("attribute_surface") or "",
        "value_raw": c.get("value_raw") or "",
        "value_norm": c.get("value_norm"),
        "modality": c.get("modality") or "",
        "polarity": c.get("polarity") or "",
        "scope": c.get("scope") or {},
        "language": _lang_of_doc(row.get("doc", "")),
        "quote": (c.get("span") or {}).get("quote", ""),
        "doc_id": f"floor-doc:{row.get('doc', '')}",
        "source_type": row.get("source_type") or "",
    }


#: OWNER RULING R-116-22 (D-a, option (iii)): the gold floor's labels come from a committed SHAPE ->
#: REFERENT-LABEL rule applied to ALL 66 gold rows, declared POST-HOC (after the pilot showed both labeller passes
#: calling the two principle x observation `bounds_anomaly` rows "not a conflict"). The answer is the pinned
#: question's — "can both statements be true of the same subject under the same conditions?" — never the
#: producer's mint class (the v0 mapping), which disagreed with it in BOTH directions:
#:   R1 scope_compatible is false                                   -> s  (different conditions)
#:   R2 the two claims have DIFFERENT modalities                     -> s  (a norm / specification / decision /
#:      projection and an instance of another modality can both hold: a violation is not a contradiction —
#:      covers bounds_anomaly, requirement_gap, the decision x specification governance row, projections)
#:   R3 same modality, scope compatible, normalised values EQUAL     -> s  (the same statement)
#:   R4 same modality, scope compatible, normalised values DIFFER    -> g  (no tolerance band: two different
#:      stated values of one quantity under the same conditions cannot both be exact — re-maps the
#:      tolerance-band `none` rows to g)
REFERENT_RULE_ID = "floor-referent-v1"


def _norm_value(claim: Mapping[str, Any]) -> Any:
    v = claim.get("value_norm")
    if isinstance(v, dict):
        return v.get("si", v.get("value", json_key(v)))
    return v if v is not None else (claim.get("value_raw") or "").strip().casefold()


def json_key(v: Any) -> str:
    import json

    return json.dumps(v, sort_keys=True, ensure_ascii=False)


def referent_label(pair: Mapping[str, Any]) -> tuple[str, str]:
    """``(g|s, rule arm)`` for one gold pair under ``REFERENT_RULE_ID``."""
    a, b = pair["a"]["claim"], pair["b"]["claim"]
    if not pair.get("scope_compatible", True):
        return "s", "R1"
    if a.get("modality") != b.get("modality"):
        return "s", "R2"
    va, vb = _norm_value(a), _norm_value(b)
    if isinstance(va, int | float) and isinstance(vb, int | float):
        equal = abs(float(va) - float(vb)) <= 1e-9 * max(1.0, abs(float(va)), abs(float(vb)))
    else:
        equal = str(va) == str(vb)
    return ("s", "R3") if equal else ("g", "R4")


def ttype_for(pair: Mapping[str, Any], label: str) -> str:
    """The pack ttype shown to the machine (recorded per item): the producer's class where it mints one;
    a `none` pair relabelled genuine is shown as `hard` (a value conflict), otherwise `semantic_advisory`;
    `bounds_anomaly` (not minted on E-final) as `hard`."""
    exp = pair["expected"]
    if exp == "none":
        return "hard" if label == "g" else "semantic_advisory"
    return "hard" if exp == "bounds_anomaly" else exp


def floor_snapshots(
    pairs: Sequence[Mapping[str, Any]],
    *,
    n_spurious: int = 20,
    seed: int = 380,
    rule: str = REFERENT_RULE_ID,
) -> list[dict[str, Any]]:
    """TensionPack snapshots (``packs.from_snapshot``-compatible) + ``label`` / ``kind`` / ``ttype_note`` /
    ``rule_arm``. ``rule`` = ``floor-referent-v1`` (R-116-22; every rule-g row + a seeded ``n_spurious`` of
    the rule-s rows) or ``v0-mint-class`` (the superseded s109 mapping, kept ONLY to reproduce the pilot kit)."""
    if rule == "v0-mint-class":
        labelled = [(p, "g", "v0") for p in pairs if p["expected"] in GENUINE_EXPECTED] + [
            (p, "s", "v0") for p in pairs if p["expected"] == "none"
        ]
    elif rule == REFERENT_RULE_ID:
        labelled = [(p, *referent_label(p)) for p in pairs]
    else:
        raise ValueError(f"unknown floor rule {rule!r}")
    gen = sorted((x for x in labelled if x[1] == "g"), key=lambda x: x[0]["id"])
    spur_all = sorted((x for x in labelled if x[1] == "s"), key=lambda x: x[0]["id"])
    spur = sorted(
        random.Random(f"{seed}|floor").sample(spur_all, min(n_spurious, len(spur_all))),
        key=lambda x: x[0]["id"],
    )
    out = []
    for p, lab, arm in gen + spur:
        a, b = _pole(p["id"], "a", p["a"]), _pole(p["id"], "b", p["b"])
        ttype = (
            TTYPE_FOR_EXPECTED.get(p["expected"], p["expected"])
            if rule == "v0-mint-class"
            else ttype_for(p, lab)
        )
        out.append(
            {
                "tension_id": f"floor-{p['id']}",
                "ttype": ttype,
                "ttype_note": f"expected={p['expected']} -> ttype={ttype}",
                "pole_claims": [a["claim_id"], b["claim_id"]],
                "poles": [a, b],
                "same_document": a["doc_id"] == b["doc_id"],
                "engine_rationale": "",
                "label": "genuine" if lab == "g" else "spurious",
                "kind": "floor_genuine" if lab == "g" else "floor_spurious",
                "rule": rule,
                "rule_arm": arm,
            }
        )
    return out


def select_real(
    p1: Mapping[str, str],
    p2: Mapping[str, str],
    frame: Mapping[str, Mapping[str, Any]],
    *,
    per_cell: int = 2,
    cap: int = 30,
    seed: int = 380,
) -> dict[str, Any]:
    """``{"canaries": {tension_id: "genuine"|"spurious"}, "per_cell": counts, "cells_without": [...]}``
    from the pilot passes (both passes the SAME confident label). Within a cell and label, same-doc and
    cross-doc alternate so both sub-strata are represented where the pilot supplies them."""
    agree: dict[tuple[str, str], dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    cells = set()
    for t, lab in p1.items():
        r = frame[t]
        if not in_scope(r):
            continue
        ck = cell_key(cell_of(r))
        cells.add(ck)
        if lab in ("g", "s") and p2.get(t) == lab:
            agree[(ck, lab)][substratum(r)].append(t)
    chosen: dict[str, str] = {}
    counts: dict[str, dict[str, int]] = defaultdict(lambda: {"genuine": 0, "spurious": 0})
    rng = random.Random(f"{seed}|real-canaries")
    for (ck, lab), subs in sorted(agree.items()):
        lists = {h: sorted(v) for h, v in subs.items()}
        for v in lists.values():
            rng.shuffle(v)
        order = [h for h in ("same", "cross") if lists.get(h)]
        k = 0
        while k < per_cell and any(lists.get(h) for h in order):
            for h in order:
                if lists.get(h) and k < per_cell:
                    chosen[lists[h].pop()] = "genuine" if lab == "g" else "spurious"
                    k += 1
        counts[ck]["genuine" if lab == "g" else "spurious"] = k
    if len(chosen) > cap:
        keep = sorted(chosen)
        rng.shuffle(keep)
        chosen = {t: chosen[t] for t in sorted(keep[:cap])}
        counts = defaultdict(lambda: {"genuine": 0, "spurious": 0})
        for t, v in chosen.items():
            counts[cell_key(cell_of(frame[t]))][v] += 1
    without = sorted(c for c in cells if not any(counts.get(c, {}).values()))
    return {
        "canaries": chosen,
        "per_cell": {c: dict(v) for c, v in sorted(counts.items())},
        "cells_without": without,
    }
