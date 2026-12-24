"""Labeller-pass ingest, the L1 labeller-validity readings, and the gold (PLAN rev 1.1 rows 1 L1 / 2c).

A LABEL is the referent answer ``g`` (a genuine conflict), ``s`` (not a conflict) or ``u`` (unsure) — never
agree/disagree with a machine (labellers never see one). Two independent blind passes per item; items the
two passes answer differently (``g`` vs ``s``, or either ``u`` against a ``g``/``s``) go to a THIRD blind
pass; after it an item takes the label ≥ 2 of the 3 passes give (``g`` or ``s``), else it is ``u`` (unsure:
excluded from every n, counted and reported per cell).

L1(i): a batch in which a REAL known-GENUINE canary is labelled ``s`` is VOID and re-run ONCE (MINOR-4); a second
void on the same batch makes its items ``u`` for that pass. The void count is reported. ⚠ (MINOR-3) the
passes are one labeller family: agreement measures SELF-CONSISTENCY, not fidelity.

Before the PREREG tag the only committed output is ``counts_summary`` (lane rule 28): no item id, no label.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

LABELS = ("g", "s", "u")
GENUINE_KINDS = ("canary_genuine", "floor_genuine")
SPURIOUS_KINDS = ("canary_spurious", "floor_spurious")
CANARY_KINDS = GENUINE_KINDS + SPURIOUS_KINDS


class LabelError(ValueError):
    pass


@dataclass
class PassResult:
    labels: dict[str, str]  # tension_id -> label (items only; canaries are kept apart)
    canary_labels: dict[str, str]  # tension_id -> label
    void_batches: list[str] = field(default_factory=list)
    unsure_by_void: int = 0


def ingest_pass(
    batch_labels: Mapping[str, Sequence[Mapping[str, Any]]],
    batch_items: Mapping[str, Sequence[str]],
    keymap: Mapping[str, Mapping[str, str]],
    *,
    reruns: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> PassResult:
    """``batch_labels`` = ``{batch_id: [{item_id, label}]}``; ``batch_items`` = the item ids each batch
    was SENT (a batch must answer every item exactly once); ``keymap`` = ``{item_id: {tension_id, kind}}``;
    ``reruns`` = the one permitted re-run of each voided batch."""
    labels: dict[str, str] = {}
    canary: dict[str, str] = {}
    voids: list[str] = []
    unsure_by_void = 0
    for bid, sent in sorted(batch_items.items()):
        got = _validated(bid, batch_labels.get(bid), sent)
        if _void(got, keymap):
            voids.append(bid)
            second = (reruns or {}).get(bid)
            if second is None:
                raise LabelError(
                    f"batch {bid} is VOID (a known-genuine canary labelled 's'): re-run it once"
                )
            got = _validated(bid + ":rerun", second, sent)
            if _void(got, keymap):
                voids.append(bid + ":rerun")
                got = dict.fromkeys(got, "u")
                unsure_by_void += sum(1 for i in got if keymap[i]["kind"] == "item")
        for item_id, lab in got.items():
            k = keymap[item_id]
            (canary if k["kind"] in CANARY_KINDS else labels)[k["tension_id"]] = lab
    return PassResult(labels, canary, voids, unsure_by_void)


def _validated(
    bid: str, rows: Sequence[Mapping[str, Any]] | None, sent: Sequence[str]
) -> dict[str, str]:
    if rows is None:
        raise LabelError(f"batch {bid}: no labels")
    out: dict[str, str] = {}
    for r in rows:
        iid, lab = str(r.get("item_id")), r.get("label")
        if lab not in LABELS:
            raise LabelError(f"batch {bid}: label {lab!r} is not one of {LABELS}")
        if iid in out:
            raise LabelError(f"batch {bid}: item answered twice")
        out[iid] = str(lab)
    if set(out) != set(sent):
        raise LabelError(
            f"batch {bid}: answered {len(out)} items, sent {len(sent)} "
            f"(missing {len(set(sent) - set(out))}, extra {len(set(out) - set(sent))})"
        )
    return out


#: Reconciled with PLAN L1(i) (Fable pilot-reading r1 MAJOR-2): only a REAL known-genuine canary voids a batch.
#: Gold-FLOOR canaries are distinguishable by form and are WEAK evidence — reported by ``canary_reading``,
#: never a void trigger (the pilot's void fired on two floor rows whose v0 label was itself wrong, R-116-22).
VOID_KINDS = ("canary_genuine",)


def _void(got: Mapping[str, str], keymap: Mapping[str, Mapping[str, str]]) -> bool:
    return any(keymap[i]["kind"] in VOID_KINDS and lab == "s" for i, lab in got.items())


def needs_third(p1: Mapping[str, str], p2: Mapping[str, str]) -> list[str]:
    """Items the two passes did not answer identically with a confident label."""
    return sorted(t for t in p1 if not (p1[t] == p2.get(t) and p1[t] in ("g", "s")))


def combine(
    p1: Mapping[str, str], p2: Mapping[str, str], p3: Mapping[str, str] | None = None
) -> dict[str, str]:
    if set(p1) != set(p2):
        raise LabelError("the two passes labelled different item sets")
    todo = needs_third(p1, p2)
    if todo and p3 is None:
        raise LabelError(f"{len(todo)} item(s) need the third pass")
    gold: dict[str, str] = {}
    for t in p1:
        if t not in todo:
            gold[t] = p1[t]
            continue
        assert p3 is not None
        if t not in p3:
            raise LabelError("the third pass is missing an item routed to it")
        c = Counter(x for x in (p1[t], p2[t], p3[t]) if x in ("g", "s"))
        top = c.most_common(1)
        gold[t] = top[0][0] if top and top[0][1] >= 2 else "u"
    return gold


def kappa(p1: Mapping[str, str], p2: Mapping[str, str]) -> float | None:
    """Cohen's kappa over the three labels, on the items both passes answered."""
    common = sorted(set(p1) & set(p2))
    n = len(common)
    if n == 0:
        return None
    po = sum(p1[t] == p2[t] for t in common) / n
    c1, c2 = Counter(p1[t] for t in common), Counter(p2[t] for t in common)
    pe = sum(c1[x] * c2[x] for x in LABELS) / (n * n)
    return None if pe == 1 else (po - pe) / (1 - pe)


def canary_reading(
    pass_canaries: Sequence[Mapping[str, str]], truth: Mapping[str, str]
) -> dict[str, Any]:
    """Per pass: labeller FD (known-genuine called ``s``) and missed-spurious over ``truth``
    (``{tension_id: g|s}`` — OWNER-CONFIRMED real canaries, or the gold floor, read separately)."""
    out = []
    for pc in pass_canaries:
        fd = sum(1 for t, v in truth.items() if v == "g" and pc.get(t) == "s")
        ms = sum(1 for t, v in truth.items() if v == "s" and pc.get(t) == "g")
        seen = sum(1 for t in truth if t in pc)
        out.append({"seen": seen, "labeller_fd": fd, "missed_spurious": ms})
    return {"truth_n": len(truth), "passes": out}


def counts_summary(
    gold: Mapping[str, str],
    cells: Mapping[str, str],
    *,
    p1: Mapping[str, str],
    p2: Mapping[str, str],
    third_n: int,
    voids: int,
) -> dict[str, Any]:
    """The ONLY pre-tag committed output: counts per cell, agreement, third-pass and void counts."""
    per: dict[str, Counter] = {}
    for t, lab in gold.items():
        per.setdefault(cells[t], Counter())[lab] += 1
    k = kappa(p1, p2)
    return {
        "items": len(gold),
        "per_cell": {c: dict(v) for c, v in sorted(per.items())},
        "raw_agreement": round(sum(p1[t] == p2.get(t) for t in p1) / len(p1), 4) if p1 else None,
        "kappa": None if k is None else round(k, 4),
        "third_pass_items": third_n,
        "void_batches": voids,
        "note": "self-consistency of one labeller family, not fidelity (MINOR-3)",
    }
