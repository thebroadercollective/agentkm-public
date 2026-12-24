"""C2 ITEM AUDIT BY CODE (KIT-PLAN r1 audit.py; CARD C2; EVAL.04): every authored case is checked before it is keyed or
loaded; a failure is NOT TESTED and the slot is replaced from the reserve (PREREG 8), never a miss.

Checks of a written record against its slot: the closed schema; the sides the class owes, each in its slot language as
the product STORES it (``km.ingest.langdetect.label_text``, a seam; the raw lid label printed apart); every value a verbatim span
that occurs ONCE in its document; the thing named inside every passage; the key the class owes (verdict, class, lead,
pair), the ranks the class owes, genuine values that differ and L-SAME values that are equal; no passage twice in a
wave. What needs the loader (the two facts on one entry after load) is the driver's (owed with P1). A T-C plant edit
touches only its span (:func:`plant_edit_ok`)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import const as K
from .manifest import Slot

VALUE_TYPES = frozenset(K.VALUE_TYPE.values())
MODALITIES = frozenset({"spec", "obs", "req", "dec", "proj", "prin", "find"})
SOURCE_RANK = {
    "standard": 1,
    "contract": 1,
    "techdoc": 2,
    "textbook": 2,
    "paper": 3,
    "email": 4,
    "chat": 4,
}
THING_TYPES = frozenset(
    {
        "person",
        "organization",
        "place",
        "product",
        "system",
        "standard",
        "document",
        "project",
        "event",
        "concept",
    }
)
REFUSALS = frozenset({"no_form", "language"})
#: lid.176 labels of the kit's languages (fa is Persian: lid.176 'fa')
LID = {"en": "en", "ru": "ru", "zh": "zh", "fa": "fa", "es": "es"}

#: (the label the product STORES for the text, the raw lid.176 top label): F6 of REVIEW-OPUS r1 (lane ckit)
Detector = Callable[[str], tuple[str, str]]


def product_detector(toml_path: Path | None = None) -> Detector:
    """The ingest stage's own labelling pass (``langdetect.label_text`` under km.toml's active set: what the stage
    stores) and, apart, the raw lid.176 label. The audit judges the STORED label; the raw one is printed apart."""
    import tomllib

    from km.ingest.langdetect import label_text, predict_top_label

    path = toml_path or Path(__file__).resolve().parents[3] / "km.toml"
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))

    def detect(text: str) -> tuple[str, str]:
        return label_text(text, cfg).language, predict_top_label(text)[0]

    return detect


def sides_owed(s: Slot) -> tuple[str, ...]:
    return ("a", "b", "c") if s.cls == "T-B3" else ("a", "b")


def _drill(s: Slot) -> str | None:
    return next((f.split("=", 1)[1] for f in s.flags if f.startswith("drill=")), None)


def key_owed(s: Slot) -> dict[str, Any]:
    """The key a slot's class owes (verdict, class, lead, pair)."""
    lead = next((f.split("=", 1)[1] for f in s.flags if f.startswith("lead=")), None)
    drill = _drill(s)
    if s.cls == "T-E":
        if drill in ("lead-a", "lead-b"):
            return {"verdict": "genuine", "class": None, "lead": drill[-1], "pair": ["a1", "b1"]}
        if drill == "must-not-replace":
            return {"verdict": "genuine", "class": None, "lead": "none", "pair": ["a1", "b1"]}
        return {"verdict": "genuine", "class": None, "lead": "none", "pair": ["a1", "b1"]}
    if s.cls == "T-B3":
        return {"verdict": "genuine", "class": None, "lead": "a", "pair": ["a1", "c1"]}
    if s.cls == "G-SCOPED":
        return {"verdict": "genuine", "class": None, "lead": "a", "pair": ["a2", "b1"]}
    if s.cls == "G-LEAD":
        return {"verdict": "genuine", "class": None, "lead": lead or "?", "pair": ["a1", "b1"]}
    if s.cls == "G-EVID":
        return {"verdict": "genuine", "class": None, "lead": "b", "pair": ["a1", "b1"]}
    if s.cls == "G-PLAIN":
        return {"verdict": "genuine", "class": None, "lead": "none", "pair": ["a1", "b1"]}
    return {"verdict": "look_alike", "class": s.cls, "lead": "none", "pair": ["a1", "b1"]}


def _rank_problems(s: Slot, ranks: Mapping[str, int]) -> list[str]:
    a, b = ranks.get("a"), ranks.get("b")
    drill = _drill(s)
    if s.cls == "G-LEAD" or drill in ("lead-a", "lead-b"):
        want = s.cls == "G-LEAD" and "lead=a" in s.flags or drill == "lead-a"
        if a is None or b is None or a == b or (a < b) != want:
            return ["ranks: the lead side is not the more authoritative source"]
        return []
    if s.cls in ("G-SCOPED", "T-B3"):
        if a is None or b is None or a >= b:
            return ["ranks: side a must out-rank side b"]
        if s.cls == "T-B3" and ranks.get("c") != b:
            return ["ranks: side c must rank as side b"]
        return []
    if a is not None and b is not None and a != b:
        return ["ranks: the two sources must be of the same rank"]
    return []


def audit_record(
    rec: Mapping[str, Any], s: Slot, detect: Detector | None, notes: list[str] | None = None
) -> list[str]:
    """Problems of one record (empty = it passes). ``detect`` None skips the language check (it is then reported)."""
    p: list[str] = []
    if rec.get("slot") != s.slot:
        return ["slot id does not match"]
    if rec.get("status") == "refused":
        return (
            []
            if rec.get("reason") in REFUSALS and set(rec) == {"slot", "status", "reason"}
            else ["refusal shape"]
        )
    if rec.get("status") != "written":
        return ["status"]
    if set(rec) != {"slot", "status", "thing", "property", "docs", "key"}:
        return ["record keys"]
    thing = rec["thing"]
    if (
        not isinstance(thing, dict)
        or thing.get("type") not in THING_TYPES
        or not str(thing.get("name") or "").strip()
    ):
        p.append("thing")
    if not str(rec["property"] or "").strip():
        p.append("property")
    docs = rec["docs"] if isinstance(rec["docs"], list) else []
    sides = tuple(d.get("side") for d in docs)
    if sides != sides_owed(s):
        return [*p, f"sides {sides} (owed {sides_owed(s)})"]
    langs = {"a": s.lang_a, "b": s.lang_b, "c": s.lang_a}
    facts: dict[str, Mapping[str, Any]] = {}
    ranks: dict[str, int] = {}
    for d in docs:
        side, text = d["side"], str(d.get("text") or "")
        if d.get("language") != langs[side]:
            p.append(f"side {side}: language field")
        if d.get("source_kind") not in SOURCE_RANK:
            p.append(f"side {side}: source kind")
        else:
            ranks[side] = SOURCE_RANK[d["source_kind"]]
        name = str(
            thing.get("name_b")
            if side == "b" and s.lang_b != s.lang_a and thing.get("name_b")
            else thing.get("name") or ""
        )
        if not name or name not in text:
            p.append(f"side {side}: the thing is not named inside its passage")
        if detect is not None and text.strip():
            stored, raw = detect(text)
            if stored != LID[langs[side]]:
                p.append(f"side {side}: language read as another")
            if raw != stored and notes is not None:
                notes.append("raw lid label differs from the stored label")
        owed_n = 2 if (s.cls == "G-SCOPED" and side == "a") else 1
        fl = d.get("facts") if isinstance(d.get("facts"), list) else []
        if len(fl) != owed_n:
            p.append(f"side {side}: {len(fl)} facts (owed {owed_n})")
        for i, f in enumerate(fl, 1):
            fid = f"{side}{i}"
            if f.get("fact") != fid:
                p.append(f"side {side}: fact id")
            facts[fid] = f
            if f.get("value_type") != K.VALUE_TYPE[s.kind]:
                p.append(f"{fid}: value type is not the slot's kind")
            if f.get("modality") not in MODALITIES or f.get("polarity") not in ("+", "-"):
                p.append(f"{fid}: modality or polarity")
            if not isinstance(f.get("scope"), dict) or not str(f.get("wording") or "").strip():
                p.append(f"{fid}: scope or wording")
            raw = str(f.get("value_raw") or "")
            in_words = _drill(s) == "value-in-words" and side == "b"
            if not raw or text.count(raw) != 1:
                p.append(f"{fid}: the value is not a span once inside its passage")
            elif (
                not in_words
                and s.kind in ("number", "date", "code")
                and not any(ch.isdigit() for ch in raw)
            ):
                p.append(f"{fid}: a {s.kind} without a digit")
            if not str(f.get("norm") or "").strip():
                p.append(f"{fid}: norm")
    p += _rank_problems(s, ranks)
    key = rec["key"] if isinstance(rec["key"], dict) else {}
    owed = key_owed(s)
    for k in ("verdict", "class", "lead"):
        if key.get(k) != owed[k]:
            p.append(f"key {k} is not what the class owes")
    pair = key.get("pair")
    if pair != owed["pair"] or any(x not in facts for x in pair or []):
        p.append("key pair")
    elif owed["verdict"] == "genuine" and _drill(s) != "value-in-words":
        if str(facts[pair[0]].get("norm")) == str(facts[pair[1]].get("norm")):
            p.append("genuine pair with equal values")
    elif s.cls == "L-SAME" and str(facts[pair[0]].get("norm")) != str(facts[pair[1]].get("norm")):
        p.append("L-SAME with different values")
    if s.cls == "G-SCOPED" and {"a1", "a2", "b1"} <= set(facts):
        p += _scoped_problems(facts)
    return p


def _scoped_problems(facts: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """n4 (U-1's mechanism): a1 and b1 are one value group (equal norm, modality and polarity), and the conflicting
    scope is b1's: scope(a2) == scope(b1) != scope(a1)."""
    a1, a2, b1 = facts["a1"], facts["a2"], facts["b1"]
    p = []
    if any(str(a1.get(k)) != str(b1.get(k)) for k in ("norm", "modality", "polarity")):
        p.append("G-SCOPED: a1 and b1 are not one value group")
    if a2.get("scope") != b1.get("scope") or a1.get("scope") == b1.get("scope"):
        p.append("G-SCOPED: the scopes are not a1 X, a2 Y, b1 Y")
    return p


def audit_wave(
    records: Iterable[Mapping[str, Any]], slots: Mapping[str, Slot], detect: Detector | None
) -> dict[str, Any]:
    """Every record of a wave: per slot its problems; a passage that occurs twice in the wave fails both cases."""
    recs = list(records)
    per: dict[str, list[str]] = {}
    notes: list[str] = []
    texts: Counter[str] = Counter()
    for r in recs:
        s = slots.get(str(r.get("slot")))
        if s is None:
            per[str(r.get("slot"))] = ["slot not in the manifest"]
            continue
        if s.slot in per:
            per[s.slot] = ["slot written twice"]
            continue
        per[s.slot] = audit_record(r, s, detect, notes)
        if r.get("status") == "written":
            texts.update(" ".join(str(d.get("text") or "").split()) for d in r.get("docs") or [])
    twice = {t for t, n in texts.items() if n > 1}
    for r in recs:
        if r.get("status") == "written" and any(
            " ".join(str(d.get("text") or "").split()) in twice for d in r["docs"]
        ):
            per.setdefault(str(r["slot"]), []).append("a passage occurs twice in the wave")
    classes = Counter(x.split(":")[0] for v in per.values() for x in v)
    return {
        "records": len(recs),
        "passed": sum(1 for v in per.values() if not v),
        "failed": sum(1 for v in per.values() if v),
        "refused": sum(1 for r in recs if r.get("status") == "refused"),
        "language_checked": detect is not None,
        "raw_label_differs": len(notes),  # printed apart, never a failure (F6)
        "classes": dict(sorted(classes.items())),
        "by_slot": per,
    }


def plant_edit_ok(original: str, edited: str, start: int, end: int, replacement: str) -> list[str]:
    """A T-C plant (CARD 6, C2): the edited window equals the original with ONLY [start, end) replaced, and the new value
    differs from the old one."""
    p: list[str] = []
    if not (0 <= start < end <= len(original)):
        return ["offsets outside the window"]
    if edited != original[:start] + replacement + original[end:]:
        p.append("the edit touches more than its span")
    if replacement == original[start:end] or not replacement.strip():
        p.append("the value did not change")
    return p


def failed_slots(result: Mapping[str, Any]) -> Sequence[str]:
    return sorted(k for k, v in result["by_slot"].items() if v)
