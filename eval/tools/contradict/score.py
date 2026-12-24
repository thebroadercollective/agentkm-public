"""THE SCORER (KIT-PLAN r1 score.py; CARD 4, 5, 7, 8; PREREG 3, 5, 6, 7, 8). Byte-deterministic: the same units and key
print the same bytes whatever their file order, names or opaque ids (C1).

INPUT. ``units``: one record a unit from an arm's driver (the drivers are owed with P1):
  {"unit": <opaque id>, "line": "E-1" | "E-2" | "E-3" (for a written unit the SEALED KEY decides E-1 or E-2, n5), "group": <slot box (E-1, E-2) or cell (E-3)>, "order": <the
   slot-hash or plant-hash order key>, "stage": 1..17 (the FIRST stage that failed, CARD 5; 15 = shown),
   "outcome": SHOWN | SET_ASIDE | HELD | NONE, "by": who decided the final act (verifier: anything its
   answer decided, a genuine pair held only because showing is dark included; code: a typing class or a code hold, mask
   key unread, colliding scope, N6; null: no act), "stored_box": <the plane's mask key of the
   two stored facts, or null>, "lead": a | b | null}
Units are the cases IN USE: box slots not dropped, and a reserve slot only as the replacement keymerge named
(``"part": "reserve", "replaces": <slot>``); an unused reserve refuses.
``key``: the SEALED key (keymerge.load_sealed), {unit: {verdict, lead, third_decided, ...}}.
``sizes``: the owner's S-1 / S-2 / S-3 answers as option letters, REQUIRED (no default: an unanswered size reads nothing).

THE TRUNCATION (M1): E-1 reads the FIRST n keyed-genuine written cases of a box in slot-hash order; E-2 the FIRST n
look-alikes of a box that REACHED (exposure stage 7+); E-3 the FIRST n keyed-genuine plants whose pair was FORMED
(exposure stage 9+) in plant-hash order. Reached and formed are fixed by the exposure stages before any act is read.
The surplus is printed apart and never counted. Fewer than n -> NO READING (never a verdict at a smaller n).
Superseded (stage 17) anywhere in a group, or PARTIAL (16) among its counted units, is a FAULT: NO READING.
THE VERDICT IS THE ALL-UNITS PRINT; the print without third-decided units is reported only (PREREG 4, m6).

THE CONTROLS (CARD 7, SENS.03; inside the scorer, before any candidate score): ALL (every pair past comparison, stage
10+, shown; code set-asides off), NONE (every verifier answer 'not': what reached the verifier is set aside),
KEY-REPLAY (the sealed key as the whole outcome). Each prints one C3 key line with PASS (known-good) or FAIL (known-bad)
when it reads as owed, and PROOF BROKEN when not: the spend stops (SENS.08). A control is read only on a group
whose candidate read is at its full n with no fault; a short or faulted group prints NO READING for itself alone (n1). THESE ARE SCORER REPLAYS: the
candidate's own units re-acted by the control's rule (the rule-and-scorer half of C3). The stub ARMS run through the
product (the ALL / NONE verifier stubs, OFF, T-B's known-bads) are the drivers', owed with P1; so are the lead and class
checks and C8 (ON twice)."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.common.jsonl import read_jsonl

from . import const as K
from .const import Refused
from .stats import pct

LINES = ("E-1", "E-2", "E-3")
_OK_STAGE = {"SHOWN": {15}, "SET_ASIDE": {12, 13}, "HELD": {13, 14}}


@dataclass(frozen=True)
class Rule:
    line: str
    n: int
    cut: int
    good: float
    bad: float

    def word(self, hits: int) -> str:
        if self.line == "E-1":
            return "MET" if hits >= self.cut else "NOT MET"
        if self.line == "E-2":
            return "WITHIN" if hits <= self.cut else "OVER"
        return "MET" if hits <= self.cut else "NOT MET"


def rules(s1: str, s2: str, s3: str) -> dict[str, Rule]:
    """The closed size table read by the owner's option letters (CARD 9)."""
    try:
        return {
            "E-1": Rule("E-1", *K.S1[s1]),
            "E-2": Rule("E-2", *K.S2[s2]),
            "E-3": Rule("E-3", *K.S3[s3]),
        }
    except KeyError as exc:
        raise Refused(
            f"size answer {exc} is not an option of CARD 9 (S-1 a|b, S-2 a|b, S-3 a|b|c)"
        ) from exc


def validate(units: Sequence[Mapping[str, Any]]) -> None:
    seen: set[str] = set()
    for u in units:
        if u["unit"] in seen:
            raise Refused("a unit appears twice")
        seen.add(u["unit"])
        if u.get("part") == "reserve" and not u.get("replaces"):
            raise Refused(
                "an unused reserve slot among the units: only keymerge.replacements put a reserve in use"
            )
        if (
            u["line"] not in LINES
            or not 1 <= int(u["stage"]) <= 17
            or u["outcome"] not in K.OUTCOMES
        ):
            raise Refused("a unit outside the closed shape")
        st = int(u["stage"])
        if u["outcome"] in _OK_STAGE and st not in _OK_STAGE[u["outcome"]]:
            raise Refused(
                f"outcome {u['outcome']} at stage {st}: the driver's trace is inconsistent"
            )
        if u["outcome"] == "NONE" and st in (12, 15):
            raise Refused(f"outcome NONE at stage {st}: the driver's trace is inconsistent")


def _exposure(u: Mapping[str, Any]) -> int:
    return int(u.get("exposure_stage", u["stage"]))


def _eligible(u: Mapping[str, Any], k: Mapping[str, Any] | None) -> bool:
    if k is None:
        return False
    if u["line"] == "E-1":
        return k["verdict"] == "genuine"
    if u["line"] == "E-2":
        return k["verdict"] == "look_alike" and _exposure(u) >= K.REACHED_FROM
    return k["verdict"] == "genuine" and _exposure(u) >= K.FORMED_FROM


def _hit(u: Mapping[str, Any]) -> bool:
    return u["outcome"] == ("SET_ASIDE" if u["line"] == "E-3" else "SHOWN")


def read_group(
    units: Sequence[Mapping[str, Any]],
    key: Mapping[str, Mapping[str, Any]],
    rule: Rule,
    *,
    no_third: bool = False,
) -> dict[str, Any]:
    elig = sorted(
        (
            u
            for u in units
            if _eligible(u, key.get(u["unit"]))
            and not (no_third and key[u["unit"]].get("third_decided"))
        ),
        key=lambda u: (u["order"], u["unit"]),
    )
    counted, surplus = elig[: rule.n], elig[rule.n :]
    hits = sum(_hit(u) for u in counted)
    fault = None
    if any(int(u["stage"]) == 17 for u in units):
        fault = "superseded (must be 0, R-147-135): a fault"
    elif any(int(u["stage"]) == 16 for u in counted):
        fault = "PARTIAL at read time: a fault"
    elif len(counted) < rule.n:
        fault = f"{len(counted)} of the {rule.n} owed"
    return {
        "eligible": len(elig),
        "n": len(counted),
        "hits": hits,
        "surplus": len(surplus),
        "surplus_hits": sum(_hit(u) for u in surplus),
        "word": "NO READING" if fault else rule.word(hits),
        "fault": fault,
        "trace": dict(sorted(Counter(int(u["stage"]) for u in counted).items())),
    }


def keyed_line(u: Mapping[str, Any], key: Mapping[str, Mapping[str, Any]]) -> str:
    """n5: a written unit's line comes from the SEALED key, never from the driver: keyed genuine -> E-1, keyed
    look-alike -> E-2 (a genuine slot keyed look-alike two of three is a look-alike of its box). E-3 stays E-3."""
    if u["line"] == "E-3":
        return "E-3"
    k = key.get(u["unit"])
    if k is None:
        return u["line"]
    return (
        "E-1" if k["verdict"] == "genuine" else "E-2" if k["verdict"] == "look_alike" else u["line"]
    )


def read_all(
    units: Sequence[Mapping[str, Any]],
    key: Mapping[str, Mapping[str, Any]],
    rls: Mapping[str, Rule],
    *,
    no_third: bool = False,
) -> dict[tuple[str, str], dict[str, Any]]:
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for u in units:
        ln = keyed_line(u, key)
        groups.setdefault((ln, u["group"]), []).append({**u, "line": ln})
    return {
        g: read_group(us, key, rls[g[0]], no_third=no_third) for g, us in sorted(groups.items())
    }


# --- the controls (CARD 7) ------------------------------------------------------------------------------------------
def control(
    units: Sequence[Mapping[str, Any]], key: Mapping[str, Mapping[str, Any]], arm: str
) -> list[dict[str, Any]]:
    """The control arm's units on the SAME real units: the exposure (stages 1 .. 8) stays, only the acts change."""
    out = []
    for u in units:
        x = dict(u)
        x["exposure_stage"] = _exposure(u)
        st = _exposure(u)
        k = key.get(u["unit"])
        if arm == "ALL":
            if st >= 10:
                x.update(stage=15, outcome="SHOWN", by="verifier")
        elif arm == "NONE":
            # every act the VERIFIER decided (shown, held not shown, set aside, cannot tell) becomes its "not"; what code
            # decided (a typing class; a hold for an unread mask key, a colliding scope, N6) stands
            if u["outcome"] == "SHOWN" or u.get("by") == "verifier":
                x.update(stage=13, outcome="SET_ASIDE", by="verifier")
        elif arm == "KEY-REPLAY":
            if k is not None:
                if k["verdict"] == "genuine":
                    x.update(stage=15, outcome="SHOWN", by="key")
                else:
                    x.update(stage=13, outcome="SET_ASIDE", by="key")
        else:
            raise Refused(f"control {arm!r}")
        out.append(x)
    return out


#: what each control must read, line by line (CARD 7): (arm, line) -> (owed word, known-good?)
OWED = {
    ("ALL", "E-2"): ("OVER", False),
    ("NONE", "E-1"): ("NOT MET", False),
    ("NONE", "E-3"): ("NOT MET", False),
    ("KEY-REPLAY", "E-1"): ("MET", True),
    ("KEY-REPLAY", "E-2"): ("WITHIN", True),
    ("KEY-REPLAY", "E-3"): ("MET", True),
}


def control_lines(
    units: Sequence[Mapping[str, Any]],
    key: Mapping[str, Mapping[str, Any]],
    rls: Mapping[str, Rule],
    readable: set[tuple[str, str]],
) -> tuple[list[str], bool]:
    """n1: a control is read only on a group whose candidate read is at its full n with no fault; another group's
    control line reads "not read (group NO READING)" and never breaks the proof of the others."""
    lines: list[str] = []
    broken = False
    for arm in ("ALL", "NONE", "KEY-REPLAY"):
        got = read_all(control(units, key, arm), key, rls)
        for (line, group), r in got.items():
            if (arm, line) not in OWED:
                continue
            owed, good = OWED[(arm, line)]
            tag = f"C3 {'KNOWN-GOOD' if good else 'KNOWN-BAD'} {arm.lower()} scorer-replay {line} {group}"
            if (line, group) not in readable:
                lines.append(f"{tag}: not read (group NO READING)")
            elif r["word"] == owed:
                lines.append(
                    f"{tag}: reads {owed} as owed ({r['hits']} of {r['n']}) -> {'PASS' if good else 'FAIL'}"
                )
            else:
                broken = True
                lines.append(
                    f"{tag}: reads {r['word']}, owed {owed} -> PROOF BROKEN: the spend stops (SENS.08)"
                )
    return lines, broken


# --- the print ------------------------------------------------------------------------------------------------------
def report(
    units: Sequence[Mapping[str, Any]],
    key: Mapping[str, Mapping[str, Any]],
    rls: Mapping[str, Rule],
    *,
    arm: str,
) -> tuple[str, bool]:
    """The whole print (ids and counts only, no text) and whether the proof broke."""
    units = sorted(units, key=lambda u: u["unit"])
    validate(units)
    out = [
        f"SCORE {K.CARD_REV} arm {arm}: {len(units)} units; keyed {sum(u['unit'] in key for u in units)}"
    ]
    for ln in LINES:
        r = rls[ln]
        out.append(f"RULE {ln}: n {r.n}, cut {r.cut}, worlds good {r.good} / bad {r.bad}")
    full = read_all(units, key, rls)
    readable = {g for g, r in full.items() if r["word"] != "NO READING"}
    c3, broken = control_lines(units, key, rls, readable)
    out += c3
    if broken:
        out.append("NO VERDICT PRINTED: a control did not read as owed (SENS.08, EVAL.32)")
        return "\n".join(out) + "\n", True
    lean = read_all(units, key, rls, no_third=True)
    for (line, group), r in full.items():
        rr = lean[(line, group)]
        out.append(
            f"{line} {group}: {r['word']} | {pct(r['hits'], r['n'])} of the first {r['n']} (eligible {r['eligible']})"
            + (f" | fault: {r['fault']}" if r["fault"] else "")
            + f" | surplus {r['surplus']} (hits {r['surplus_hits']}, never counted)"
            + f" | report only, without third-decided: {rr['hits']}/{rr['n']}"
        )
        out.append(
            f"  trace {line} {group}: "
            + ", ".join(f"{K.STAGES[s]} {n}" for s, n in r["trace"].items())
        )
    mism = Counter(
        (u["group"], u.get("stored_box") or "none")
        for u in units
        if keyed_line(u, key) != "E-3" and u.get("stored_box") != u["group"]
    )
    out.append(
        "STORED KEY TABLE (slot box -> stored mask key, traced losses of the slot box): "
        + ("; ".join(f"{a} -> {b} {n}" for (a, b), n in sorted(mism.items())) or "all equal")
    )
    return "\n".join(out) + "\n", False


def load_units(paths: Iterable[Path]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(paths, key=lambda x: str(x)):
        out += read_jsonl(p)
    return out


def write(out: Path, text: str) -> str:
    data = text.encode("utf-8")
    out.write_bytes(data)
    return hashlib.sha256(data).hexdigest()
