"""OI-691: the CROSS-SCRIPT silver matcher (lane s145-rekey, Wave 10 charter c:705) — a NEW module, so the registered
matchers' bytes (``silver_strata_score._matches``, ``g7_reading.loose_match``; OI-680's PREREG pins them) do not move.

THE CLASS (OI-691; session-132 lane ZHQ p02): the registered silver matchers score a fact MISSED when the value matches,
the two source quotes overlap in the chunk's text, and the entity surfaces differ only in SCRIPT (one Han-bearing, one
not) — a zh-differential, non-target class. The ZHQ "span" rule rescues it, but credits a value SUBSTRING match
('10' in '100'), and its false-rescue rate was UNMEASURED (OI-691 owed (1)).

THE FIX (this module): :func:`xscript_rescue` rescues a pair the registered matchers miss iff
  * the two values are EQUAL after the registered normalisation (``silver_strata_score._norm``) — never a substring;
  * both entity surfaces are non-empty and exactly ONE carries a Han character (the class itself; a same-script miss
    is not rescued; review m4);
  * the silver quote and the claim quote are each located VERBATIM in the chunk text and their spans OVERLAP (a
    provenance check — no LLM-vs-LLM string equality, OI-487 / EVAL.12).
:func:`span_match` = raw OR loose OR the rescue: the reading ``span`` beside raw / loose / s_tier1. The ZHQ substring
rule is kept as ``xscript_rescue(..., value_rule="substring")`` for the record (``span_substr``), report-only.

THE SEEDED WRONG-ENTITY CANARIES (OI-691 owed (1); zero model cost; :func:`seeded_canaries`): from each real pair the
rescue accepts, two KNOWN-BAD copies are synthesised on the same chunk — (a) ``value_extended``: the claim's value with
one digit appended ('10' -> '100'), and (b) ``value_swapped``: the claim's value replaced by ANOTHER silver fact's value
from the same chunk (a different entity's value in the same sentence) — and every one must be REJECTED. The real pair
itself is the KNOWN-GOOD. ``canary_report`` counts accepted known-bads (must be 0) per class, for both value rules:
the substring rule's acceptance of (a) is the substring rule's bound. NOTE: (a) and (b) change the VALUE, which the equal
rule rejects by construction, so they show the value check works, not the wrong-ENTITY bound. That bound is (c)
``entity_swapped`` (kind ``exposure``): another claim of the same chunk, a different entity in the other script, given
the silver fact's value and keeping its own quote; the accepted share is REPORTED (an upper bound), never asserted 0.

Registration (OI-691 owed (2)): the rule is REPORT-ONLY until a PREREG revision registers it before a zh silver reading
of record; nothing here writes a strata row or reads a lever.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import g7_reading as g7
import silver_strata_score as sss

from km.common.jsonl import jsonl_lines

HAN = re.compile("[\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff]")
ValueRule = Literal["equal", "substring"]


def has_han(s: str | None) -> bool:
    return bool(HAN.search(s or ""))


def value_hit(a: str | None, b: str | None, rule: ValueRule = "equal") -> bool:
    x, y = sss._norm(a), sss._norm(b)
    if not (x and y):
        return False
    return x == y if rule == "equal" else (x == y or x in y or y in x)


def span_of(text: str, quote: str | None) -> tuple[int, int] | None:
    q = (quote or "").strip()
    if not q:
        return None
    i = text.find(q)
    return (i, i + len(q)) if i >= 0 else None


def overlap(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    return bool(a and b and a[0] < b[1] and b[0] < a[1])


def xscript_rescue(
    x: Mapping[str, Any], c: Mapping[str, Any], text: str, *, value_rule: ValueRule = "equal"
) -> bool:
    """The cross-script class only (module doc). Pure."""
    if not value_hit(x.get("value_raw"), c.get("value_raw"), value_rule):
        return False
    # review m4: both entity surfaces non-empty (the registered matchers require it; has_han('') is False)
    if not (sss._norm(x.get("entity_surface")) and sss._norm(c.get("entity_surface"))):
        return False
    if has_han(x.get("entity_surface")) == has_han(c.get("entity_surface")):
        return False
    return overlap(span_of(text, x.get("quote")), span_of(text, c.get("quote")))


def registered_match(x: Mapping[str, Any], c: Mapping[str, Any]) -> bool:
    return bool(sss._matches(dict(x), dict(c)) or g7.loose_match(dict(x), dict(c)))


def span_match(
    x: Mapping[str, Any], c: Mapping[str, Any], text: str, *, value_rule: ValueRule = "equal"
) -> bool:
    return registered_match(x, c) or xscript_rescue(x, c, text, value_rule=value_rule)


def _read(pack: Path, name: str) -> list[dict[str, Any]]:
    p = Path(pack) / name
    return [json.loads(x) for x in jsonl_lines(p.read_text(encoding="utf-8")) if x.strip()]


def span_tallies(pack: Path, *, value_rule: ValueRule = "equal") -> dict[str, Any]:
    """The ``span`` reading's per-cell, per-document tallies on the SCORER'S denominators (``g7_reading.pack_tallies``'
    raw docs, same order), as a g7-tallies-shaped dict whose every doc carries one ``span`` entry. Pure over the pack."""
    raw = g7.pack_tallies(pack)
    chunks = _read(pack, sss.PACK_CHUNKS_FILE)
    claims = _read(pack, sss.PACK_CLAIMS_FILE)
    silver = [x for x in _read(pack, sss.PACK_SILVER_FILE) if x.get("kind") == sss.SCORED_KIND]
    cell_of = {c["chunk_id"]: f"{c['source_type']}/{c['language']}" for c in chunks}
    doc_of = {c["chunk_id"]: str(c.get("doc_id") or c["chunk_id"]) for c in chunks}
    text_of = {c["chunk_id"]: c.get("text") or "" for c in chunks}
    seen: set[tuple[str, str, str]] = set()
    dedup: list[dict[str, Any]] = []
    for c in claims:
        k = (c["chunk_id"], sss._norm(c["entity_surface"]), sss._norm(c["value_raw"]))
        if k not in seen:
            seen.add(k)
            dedup.append(c)
    by_chunk_c: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in dedup:
        by_chunk_c[c["chunk_id"]].append(c)
    by_chunk_s: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in silver:
        by_chunk_s[x["chunk_id"]].append(x)
    t: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(g7._zero))
    for x in silver:
        cid = x["chunk_id"]
        hit = any(
            span_match(x, c, text_of[cid], value_rule=value_rule) for c in by_chunk_c.get(cid, [])
        )
        d = t[cell_of[cid]][doc_of[cid]]
        d["r_n"] += 1
        d["r_hit"] += int(hit)
    for c in dedup:
        cid = c["chunk_id"]
        if cid not in cell_of:
            continue
        hit = any(
            span_match(x, c, text_of[cid], value_rule=value_rule) for x in by_chunk_s.get(cid, [])
        )
        d = t[cell_of[cid]][doc_of[cid]]
        d["p_n"] += 1
        d["p_hit"] += int(hit)
    out = {"kind": "g7-tallies", "pack_sha256": raw["pack_sha256"], "cells": {}}
    for key, cell in raw["cells"].items():
        docs_sorted = sorted(t[key]) if key in t else []
        # the scorer's document order is sorted doc ids (g7_reading.pack_tallies); denominators must agree
        span_docs = [dict(t[key][d]) for d in docs_sorted]
        if [(d["r_n"], d["p_n"]) for d in span_docs] != [
            (d["raw"]["r_n"], d["raw"]["p_n"]) for d in cell["docs"]
        ]:
            raise g7.Refusal(f"{key}: the span reading's denominators differ from the scorer's")
        out["cells"][key] = {
            **{k: v for k, v in cell.items() if k != "docs"},
            "docs": [{"span": d} for d in span_docs],
        }
    return out


def span_scores(span: Mapping[str, Any]) -> dict[str, Any]:
    """``g7_reading.scores_from_tallies``' shape for the ``span`` reading (same rounding, same per-document keys)."""
    cells: dict[str, Any] = {}
    ct: dict[str, dict[str, dict[str, int]]] = {}
    for key, cell in span["cells"].items():
        per_doc = {f"d{i:05d}": dict(d["span"]) for i, d in enumerate(cell["docs"])}
        ct[key] = per_doc
        rn = sum(v["r_n"] for v in per_doc.values())
        rh = sum(v["r_hit"] for v in per_doc.values())
        pn = sum(v["p_n"] for v in per_doc.values())
        ph = sum(v["p_hit"] for v in per_doc.values())
        cells[key] = {
            "source_type": cell["source_type"],
            "language": cell["language"],
            "n_silver": rn,
            "n_claims": pn,
            "silver_recall_floor": round(rh / rn, 4) if rn else None,
            "silver_precision": round(ph / pn, 4) if pn else None,
            "chunks": int(cell.get("chunks") or 0),
        }
    return {"cells": cells, "cluster_tallies": ct}


# ------------------------------------------------------------------------------------------- the canaries
def _extend(v: str) -> str:
    return v + "0"


def seeded_canaries(
    silver: Sequence[Mapping[str, Any]],
    claims: Sequence[Mapping[str, Any]],
    text_of: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Every real pair the EQUAL rescue accepts (and the registered matchers miss) -> its known-good + two known-bads
    (module doc), plus the ``exposure:entity_swapped`` seeds (the rule's real false-rescue exposure; reported, not 0).
    Rows: {kind, cls, x, c, text_chunk}; ``x`` / ``c`` are dicts (no new text: the claim's own fields with
    one value changed)."""
    by_chunk_s: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for x in silver:
        by_chunk_s[x["chunk_id"]].append(x)
    by_chunk_c: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for c in claims:
        by_chunk_c[c["chunk_id"]].append(c)
    out: list[dict[str, Any]] = []
    for c in claims:
        cid = c["chunk_id"]
        text = text_of.get(cid, "")
        for x in by_chunk_s.get(cid, []):
            if registered_match(x, c) or not xscript_rescue(x, c, text):
                continue
            out.append(
                {"kind": "known_good", "cls": "real_pair", "x": dict(x), "c": dict(c), "chunk": cid}
            )
            out.append(
                {
                    "kind": "known_bad",
                    "cls": "value_extended",
                    "x": dict(x),
                    "c": {**c, "value_raw": _extend(str(c.get("value_raw") or ""))},
                    "chunk": cid,
                }
            )
            others = [
                o
                for o in by_chunk_s[cid]
                if sss._norm(o.get("value_raw"))
                and sss._norm(o.get("value_raw")) != sss._norm(x.get("value_raw"))
            ]
            if others:
                o = sorted(
                    others,
                    key=lambda r: str(
                        r.get("silver_id") or r.get("label_id") or r.get("value_raw")
                    ),
                )[0]
                out.append(
                    {
                        "kind": "known_bad",
                        "cls": "value_swapped",
                        "x": dict(x),
                        "c": {**c, "value_raw": o.get("value_raw")},
                        "chunk": cid,
                    }
                )
            # the rule's REAL exposure (review of the lane, before hand-back): the SAME value on a DIFFERENT entity in
            # the other script — each other claim of the chunk whose entity differs from c's and whose script differs
            # from x's, keeping its own entity and quote, with x's value. The rule never compares entities, so the
            # accepted share is the measured false-rescue bound (an upper bound: some are the same entity worded
            # differently); it is reported, never asserted to be 0.
            for c2 in by_chunk_c.get(cid, []):
                if sss._norm(c2.get("entity_surface")) == sss._norm(c.get("entity_surface")):
                    continue
                if has_han(c2.get("entity_surface")) == has_han(x.get("entity_surface")):
                    continue
                out.append(
                    {
                        "kind": "exposure",
                        "cls": "entity_swapped",
                        "x": dict(x),
                        "c": {**c2, "value_raw": x.get("value_raw")},
                        "chunk": cid,
                    }
                )
    return out


def canary_report(
    canaries: Sequence[Mapping[str, Any]],
    text_of: Mapping[str, str],
    rules: Sequence[ValueRule] = ("equal", "substring"),
) -> dict[str, Any]:
    """Per value rule: known-goods accepted / total, known-bads ACCEPTED per class (the false rescues; equal must be 0)."""
    rep: dict[str, Any] = {}
    for rule in rules:
        acc: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for k in canaries:
            ok = span_match(k["x"], k["c"], text_of.get(k["chunk"], ""), value_rule=rule)
            key = f"{k['kind']}:{k['cls']}"
            acc[key][0] += int(ok)
            acc[key][1] += 1
        rep[rule] = {k: {"accepted": v[0], "of": v[1]} for k, v in sorted(acc.items())}
    return rep


def verdicts_for(
    tallies: Mapping[str, Any],
    span_by_rule: Mapping[str, Mapping[str, Any]],
    targets: Sequence[str],
) -> dict[str, Any]:
    """Per target: the guarded G7 verdict (``g7_reading.read_one``) and point figures under raw / loose / s_tier1 and
    each span rule — the SAME rule (silver-matched-control-v1, z, controls) on every reading. REPORT-ONLY."""
    built = {r: g7.scores_from_tallies(dict(tallies), r) for r in g7.READINGS}
    for name, sp_t in span_by_rule.items():
        built[name] = span_scores(sp_t)
    out: dict[str, Any] = {}
    for key in targets:
        out[key] = {}
        for r, sc in built.items():
            one = g7.read_one(sc, key)
            cell = sc["cells"].get(key, {})
            out[key][r] = {
                "guarded": one["guarded"],
                "point": one["point"],
                "skip": one["skip"],
                "recall": cell.get("silver_recall_floor"),
                "precision": cell.get("silver_precision"),
                "n_silver": cell.get("n_silver"),
                "n_claims": cell.get("n_claims"),
                "margins": {
                    m: round(v["margin"], 4) for m, v in (one.get("metrics") or {}).items()
                },
                "control": next(iter((one.get("metrics") or {}).values()), {}).get("control_cell"),
            }
    return out
