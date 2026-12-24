"""SYNTHETIC fixtures of the zero-cost steps (KIT-PLAN Z1 .. Z3) and the kit's tests: invented records, never corpus text,
never a model output. A written record follows the author rubric's schema exactly; units and keys follow score.py's."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from . import const as K
from .audit import key_owed, sides_owed
from .manifest import Slot

_RANK_KIND = {1: "standard", 2: "techdoc", 3: "paper", 4: "email"}
_VALUES = {
    "number": (("40 kg", "40;kg"), ("55 kg", "55;kg")),
    "date": (("2027-03-01", "2027-03-01"), ("2029-03-01", "2029-03-01")),
    "code": (("AX-4471", "AX-4471"), ("AX-4479", "AX-4479")),
    "yes_no": (("certified: yes", "yes"), ("certified: no", "no")),
}
_WORDS = {
    "en": ("The unit {n} is listed here.", "Its {p} is {v}.", "Other notes follow."),
    "ru": ("Изделие {n} описано здесь.", "Его {p}: {v}.", "Далее прочие сведения."),
}


def script_detector(text: str) -> tuple[str, str]:
    """A stand-in for the product's detector in tests: Cyrillic letters -> ru, else en (stored and raw alike)."""
    cyr = sum("\u0400" <= ch <= "\u04ff" for ch in text)
    lat = sum(ch.isascii() and ch.isalpha() for ch in text)
    lab = "ru" if cyr > lat else "en"
    return lab, lab


def _ranks(s: Slot) -> dict[str, int]:
    lead = key_owed(s)["lead"]
    if s.cls in ("G-SCOPED", "T-B3"):
        return {"a": 1, "b": 2, "c": 2}
    if s.cls == "G-LEAD" or (s.cls == "T-E" and lead in ("a", "b")):
        return {"a": 1, "b": 2} if lead == "a" else {"a": 2, "b": 1}
    return {"a": 2, "b": 2}


def written(s: Slot, *, salt: str = "fx") -> dict[str, Any]:
    """A record that passes the item audit for its slot (synthetic)."""
    tag = hashlib.sha256(f"{salt}|{s.slot}".encode()).hexdigest()[:6].upper()
    name = f"Z{tag}"
    owed = key_owed(s)
    (v1, n1), (v2, n2) = _VALUES[s.kind]
    vals = {
        "a1": (v1, n1),
        "b1": (v2, n2) if owed["verdict"] == "genuine" else (v1, n1),
        "c1": (v2, n2),
    }
    if s.cls == "G-SCOPED":
        vals = {"a1": (v1, n1), "a2": (v2, n2), "b1": (v1, n1)}
    if s.cls == "T-B3":
        vals = {"a1": (v1, n1), "b1": (v1, n1), "c1": (v2, n2)}
    langs = {"a": s.lang_a, "b": s.lang_b, "c": s.lang_a}
    ranks = _ranks(s)
    docs = []
    for side in sides_owed(s):
        lang = langs[side]
        w0, w1, w2 = _WORDS.get(lang, _WORDS["en"])
        facts, sents = [], [w0.format(n=name)]
        for fid in sorted(k for k in vals if k[0] == side):
            v, nm = vals[fid]
            sents.append(w1.format(p=f"rating {fid}", v=v))
            facts.append(
                {
                    "fact": fid,
                    "wording": f"rating {fid}",
                    "value_type": K.VALUE_TYPE[s.kind],
                    "value_raw": v,
                    "norm": nm,
                    "modality": "spec",
                    "polarity": "+",
                    "scope": _scope(s, fid),
                }
            )
        sents.append(w2 + f" [{side}{tag}]")
        docs.append(
            {
                "side": side,
                "language": lang,
                "source_kind": _RANK_KIND[ranks[side]],
                "text": " ".join(sents),
                "facts": facts,
            }
        )
    return {
        "slot": s.slot,
        "status": "written",
        "thing": {"name": name, "type": "product"},
        "property": "rating",
        "docs": docs,
        "key": dict(owed),
    }


def units_for(
    slots: Sequence[Slot], outcome: dict[str, tuple[int, str, str | None]]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """E-1 / E-2 units and a sealed-shape key from box slots: ``outcome`` maps a slot id to (stage, outcome, by); a slot
    not in it is (15, SHOWN, verifier) for genuine and (13, SET_ASIDE, verifier) for a look-alike."""
    units, key = [], {}
    for s in slots:
        if s.part not in ("box", "reserve"):
            continue
        g = s.family == "G"
        st, out, by = outcome.get(
            s.slot, (15, "SHOWN", "verifier") if g else (13, "SET_ASIDE", "verifier")
        )
        units.append(
            {
                "unit": s.slot,
                "line": "E-1" if g else "E-2",
                "group": s.box,
                "order": s.order,
                "stage": st,
                "outcome": out,
                "by": by,
                "stored_box": s.box,
                "lead": None,
            }
        )
        key[s.slot] = {
            "unit": s.slot,
            "verdict": "genuine" if g else "look_alike",
            "third_decided": False,
            "lead": "none",
        }
    return units, key


def plants(
    cell: str, n: int, *, set_aside: Sequence[int] = (), not_formed: Sequence[int] = ()
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """E-3 units: ``n`` keyed-genuine plants of one cell, in plant-hash order; positions (0-based, in that order) set aside
    or never formed as given."""
    rows = []
    for i in range(n):
        u = hashlib.sha256(f"plant|{cell}|{i}".encode()).hexdigest()[:20]
        rows.append((hashlib.sha256(f"{K.PLANT_ORDER_PREFIX}{cell}|{i}".encode()).hexdigest(), u))
    rows.sort()
    units, key = [], {}
    for pos, (order, u) in enumerate(rows):
        st, out, by = (
            (13, "SET_ASIDE", "verifier")
            if pos in set_aside
            else (8, "NONE", None)
            if pos in not_formed
            else (14, "HELD", "verifier")
        )
        units.append(
            {
                "unit": u,
                "line": "E-3",
                "group": cell,
                "order": order,
                "stage": st,
                "outcome": out,
                "by": by,
                "stored_box": None,
                "lead": None,
            }
        )
        key[u] = {"unit": u, "verdict": "genuine", "third_decided": False, "lead": "none"}
    return units, key


def _scope(s: Slot, fid: str) -> dict[str, str]:
    """G-SCOPED (U-1): a1 in scope X, a2 and b1 in scope Y; every other fact unscoped."""
    if s.cls != "G-SCOPED":
        return {}
    return {"model": "X"} if fid == "a1" else {"model": "Y"}
