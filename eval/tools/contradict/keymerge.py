"""THE KEY (KIT-PLAN r1 keymerge.py; PREREG section 4; EVAL.12, EVAL.14).

Written cases: the author's key and the keyer's blind read are joined by OPAQUE ID through the read's item map and
compared on CLOSED ENUMS only (genuine / look-alike / cannot tell; lead a / b / c / none). Agree -> key. A split on
genuine against not -> a third blind read; two of three -> key, marked third-decided; no two agree -> the case is
dropped and replaced from the reserve. T-C units: two keyer reads, the same third rule.

KIT READING (REVIEW-OPUS r1 lane ckit F4): a keyer 'cannot_tell' is a SPLIT against either key (a third read decides),
so an unclear case never becomes a key without a second agreeing read. A look-alike class
split or a lead split is reported (C4 of bench-conf: no consequence); a genuine key's lead is keyed only where the two
reads agree.

Keys are SEALED (sha256) before any arm is scored; a sealed key file is never rewritten. Every print is counts only."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from km.common.jsonl import read_jsonl

from . import const as K
from .const import Refused
from .manifest import Slot

VERDICTS = frozenset({"genuine", "look_alike", "cannot_tell"})
LEADS = frozenset({"a", "b", "c", "none"})


def _g(v: str | None) -> str:
    """genuine -> G; look_alike -> N; cannot_tell or anything unread -> U."""
    return {"genuine": "G", "look_alike": "N"}.get(v or "", "U")


def read_keyer(
    lines: Iterable[Mapping[str, Any]], item_map: Mapping[str, str]
) -> dict[str, dict[str, Any]]:
    """One keyer read -> {slot: decision}; a line outside the closed shape refuses the whole read (never repaired)."""
    out: dict[str, dict[str, Any]] = {}
    for i, r in enumerate(lines, 1):
        if (
            set(r) != {"item", "verdict", "class", "lead"}
            or r["verdict"] not in VERDICTS
            or r["lead"] not in LEADS
        ):
            raise Refused(f"keyer line {i}: not the closed shape")
        if r["verdict"] == "look_alike" and r["class"] not in K.LOOK:
            raise Refused(f"keyer line {i}: a look-alike without its class")
        if r["verdict"] != "look_alike" and r["class"] is not None:
            raise Refused(f"keyer line {i}: a class without a look-alike")
        slot = item_map.get(str(r["item"]))
        if slot is None:
            raise Refused(f"keyer line {i}: an item id not in the read's map")
        if slot in out:
            raise Refused(f"keyer line {i}: an item read twice")
        out[slot] = {"verdict": r["verdict"], "class": r["class"], "lead": r["lead"]}
    return out


def author_key(rec: Mapping[str, Any]) -> dict[str, Any]:
    k = rec["key"]
    return {"verdict": k["verdict"], "class": k["class"], "lead": k["lead"]}


def join(
    first: Mapping[str, Mapping[str, Any]],
    second: Mapping[str, Mapping[str, Any]],
    third: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per unit: 'key' (genuine / look_alike), 'third' (third-decided), or 'needs_third' / 'drop'."""
    third = third or {}
    out: dict[str, dict[str, Any]] = {}
    for u in sorted(set(first) | set(second)):
        a, b = first.get(u), second.get(u)
        if a is None or b is None:
            out[u] = {"state": "unread"}
            continue
        ga, gb = _g(a["verdict"]), _g(b["verdict"])
        rec: dict[str, Any] = {"class_split": False, "lead_split": False}
        if ga == gb and ga != "U":
            rec.update(
                state="key", verdict="genuine" if ga == "G" else "look_alike", third_decided=False
            )
        elif u not in third:
            out[u] = {"state": "needs_third"}
            continue
        else:
            gc = _g(third[u]["verdict"])
            votes = Counter(x for x in (ga, gb, gc) if x != "U")
            top = [v for v, n in votes.items() if n >= 2]
            if not top:
                out[u] = {"state": "drop"}
                continue
            rec.update(
                state="key",
                verdict="genuine" if top[0] == "G" else "look_alike",
                third_decided=True,
            )
        reads = [
            x
            for x in (a, b, third.get(u))
            if x is not None and _g(x["verdict"]) == ("G" if rec["verdict"] == "genuine" else "N")
        ]
        if rec["verdict"] == "look_alike":
            classes = {x["class"] for x in reads}
            rec["class"] = reads[0]["class"] if len(classes) == 1 else None
            rec["class_split"] = len(classes) > 1
            rec["lead"] = "none"
        else:
            leads = {x["lead"] for x in reads}
            rec["lead"] = reads[0]["lead"] if len(leads) == 1 else None
            rec["lead_split"] = len(leads) > 1
            rec["class"] = None
        out[u] = rec
    return out


def counts(joined: Mapping[str, Mapping[str, Any]]) -> dict[str, int]:
    """Counts only (EVAL.14)."""
    c = Counter(v["state"] for v in joined.values())
    keyed = [v for v in joined.values() if v["state"] == "key"]
    return {
        "units": len(joined),
        "keyed": c["key"],
        "keyed_genuine": sum(v["verdict"] == "genuine" for v in keyed),
        "keyed_look_alike": sum(v["verdict"] == "look_alike" for v in keyed),
        "third_decided": sum(bool(v.get("third_decided")) for v in keyed),
        "needs_third": c["needs_third"],
        "dropped": c["drop"],
        "unread": c["unread"],
        "class_split": sum(bool(v.get("class_split")) for v in keyed),
        "lead_split": sum(bool(v.get("lead_split")) for v in keyed),
    }


def canary_check(
    author: Mapping[str, Mapping[str, Any]],
    keyer: Mapping[str, Mapping[str, Any]],
    box_slots: Sequence[str],
) -> dict[str, Any]:
    """CARD 10's stop rule on the canary's box-type cases: splits on GENUINE against NOT-GENUINE >= 3 STOP (F4 of
    REVIEW-OPUS r1 lane ckit). A keyer cannot_tell is not counted in the stop (it still takes a third read in
    :func:`join`) and is printed on its own line; a case missing from either seat stops."""
    missing = [s for s in box_slots if s not in author or s not in keyer]
    both = [s for s in box_slots if s in author and s in keyer]
    splits = sum(
        1
        for s in both
        if "U" not in (_g(author[s]["verdict"]), _g(keyer[s]["verdict"]))
        and _g(author[s]["verdict"]) != _g(keyer[s]["verdict"])
    )
    cannot = sum(1 for s in both if keyer[s]["verdict"] == "cannot_tell")
    stop = splits >= K.CANARY_SPLIT_STOP or bool(missing)
    return {
        "box_cases": len(box_slots),
        "joined": len(both),
        "missing": len(missing),
        "splits": splits,
        "cannot_tell": cannot,
        "verdict": "STOP" if stop else "GO",
        "line": f"CANARY KEY CHECK: {splits} genuine-against-not split(s) of {len(box_slots)} box-type cases (stop at "
        f"{K.CANARY_SPLIT_STOP}); missing {len(missing)} -> {'STOP' if stop else 'GO'}",
        "cannot_tell_line": f"CANARY KEY CHECK: keyer cannot_tell {cannot} of {len(both)} (not in the stop; each takes "
        "a third read)",
    }


def replacements(
    dropped: Sequence[str], slots: Mapping[str, Slot], used: Iterable[str] = ()
) -> tuple[list[tuple[str, str]], list[str]]:
    """KIT RULE (flagged): a dropped or NOT-TESTED box slot takes the lowest unused reserve rank of its own box and class,
    else of its own box and family (G / L); none left -> unreplaced (its box may read NO READING)."""
    taken = set(used)
    pairs: list[tuple[str, str]] = []
    left: list[str] = []
    reserve = sorted(
        (s for s in slots.values() if s.part == "reserve"),
        key=lambda s: (s.box, s.reserve_rank or 0),
    )
    for d in sorted(dropped, key=lambda x: slots[x].order):
        s = slots[d]
        pick = next(
            (r for r in reserve if r.slot not in taken and r.box == s.box and r.cls == s.cls), None
        )
        pick = pick or next(
            (r for r in reserve if r.slot not in taken and r.box == s.box and r.family == s.family),
            None,
        )
        if pick is None:
            left.append(d)
        else:
            taken.add(pick.slot)
            pairs.append((d, pick.slot))
    return pairs, left


def seal(path: Path, joined: Mapping[str, Mapping[str, Any]]) -> str:
    """Write the key file once and return its sha256; KEY-SEAL.txt beside it records it. A sealed file never changes."""
    rows = [
        {"unit": u, **{k: v for k, v in r.items() if k != "state"}}
        for u, r in sorted(joined.items())
        if r["state"] == "key"
    ]
    if any(r["state"] in ("needs_third", "unread") for r in joined.values()):
        raise Refused("units still owe a read: the key is not sealed")
    data = b"".join(
        json.dumps(r, sort_keys=True, ensure_ascii=False).encode() + b"\n" for r in rows
    )
    sha = hashlib.sha256(data).hexdigest()
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise Refused(f"{path} is sealed with other content: a key is never rewritten")
        return sha
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    with (path.parent / "KEY-SEAL.txt").open("a", encoding="utf-8") as f:
        f.write(f"{sha}  {path.name}  units {len(rows)}\n")
    return sha


def load_sealed(path: Path) -> dict[str, dict[str, Any]]:
    seal_file = path.parent / "KEY-SEAL.txt"
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if not seal_file.exists() or f"{sha}  {path.name}" not in seal_file.read_text(encoding="utf-8"):
        raise Refused(
            f"{path}: not sealed (KEY-SEAL.txt has no line for its sha256); no arm is scored on it"
        )
    return {r["unit"]: r for r in read_jsonl(path)}
