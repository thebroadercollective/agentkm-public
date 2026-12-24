"""THE GRADING UNITS of the trial (card 5.1, 5.3) and GATE G-1 (7.4), built after the capture at zero model cost.

ONE SENTENCE SPLITTER (``sentences``) for every unit kind and for the plant builders, so a sentence number means the
same thing to the grader, the planter and the scorer: an answer's non-empty lines in order; a heading or table line is
one sentence; any other line is cut after a sentence terminator (. ! ? and their CJK / Arabic forms) that is followed
by a space or the line end, a citation group right after the terminator staying with its sentence.

THE CITED-PASSAGE WAY's unit: the question, the numbered sentences of ONE answer, the passages that answer cites
(lane A's delivered blocks, by their [n]), the checklist (fact ids and statements). THE CHECKLIST WAY's unit: the
question, TWO answers' numbered sentences under neutral labels in a seeded order, the checklist once, no passages.
Neither names an arm, a run or a plant (the registry keeps that, 5.3).

THE ON-1 MINUS OFF-1 MEAN (review I.5, OD-5): no printer of this kit prints it or any figure it can be recovered
from; it is R2-r0's, computed after its proof.

G-1 recomputes the text volume from the frozen capture (lane A's records.jsonl and local-only/texts.jsonl, unit ids
``item|arm|run``) and prints the projection at the three multiples on record against the approval."""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from gradekit import shard_budget as SB

from . import const as C

_TERM = re.compile(r"(?<=[.!?。！？؟])(?:\s*(?:\[\d+(?:\s*[,–-]\s*\d+)*\])+)?(?=\s|$)")
_HEAD = re.compile(r"^\s*(?:#{1,6}\s|\|)")
_CITE = re.compile(r"\[(\d+)\]")


def sentences(markdown: str) -> list[str]:
    out: list[str] = []
    for ln in (markdown or "").split("\n"):
        if not ln.strip():
            continue
        if _HEAD.match(ln):
            out.append(ln.strip())
            continue
        pos = 0
        for m in _TERM.finditer(ln):
            piece = ln[pos : m.end()].strip()
            if piece:
                out.append(piece)
            pos = m.end()
        rest = ln[pos:].strip()
        if rest:
            out.append(rest)
    return out


def cited_numbers(text: str) -> list[int]:
    return sorted({int(n) for n in _CITE.findall(text or "")})


def cited_view(
    unit: str,
    question: str,
    answer: Sequence[str],
    blocks: Sequence[Mapping[str, Any]],
    checklist: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The cited-passage way's unit (``answer`` already split; ``blocks`` lane A's delivered blocks {n, text})."""
    cited = set(cited_numbers(" ".join(answer)))
    return {
        "unit_id": unit,
        "question": question,
        "answer": [{"n": i, "text": s} for i, s in enumerate(answer, 1)],
        "passages": [
            {"cite": int(b["n"]), "text": str(b.get("text") or "")}
            for b in blocks
            if int(b["n"]) in cited
        ],
        "checklist": [{"fact_id": f["fact_id"], "statement": f["statement"]} for f in checklist],
    }


def paired_view(
    unit: str,
    question: str,
    first: Sequence[str],
    second: Sequence[str],
    checklist: Sequence[Mapping[str, Any]],
    seed: int,
) -> tuple[dict[str, Any], bool]:
    """The checklist way's unit: two answers under the labels X and Y in a seeded order (returns the unit and whether
    the given first answer is Y)."""
    swap = random.Random(f"{seed}:{unit}").random() < 0.5
    x, y = (second, first) if swap else (first, second)
    return (
        {
            "unit_id": unit,
            "question": question,
            "answers": {
                "X": [{"n": i, "text": s} for i, s in enumerate(x, 1)],
                "Y": [{"n": i, "text": s} for i, s in enumerate(y, 1)],
            },
            "checklist": [
                {"fact_id": f["fact_id"], "statement": f["statement"]} for f in checklist
            ],
        },
        swap,
    )


def blind_id(*parts: str) -> str:
    from .util import hkey

    return "u-" + hkey("trial-t-grade", *parts)[:14]


# ------------------------------------------------------------------------------------------------ G-1
REAL_CITED = (("on", 1), ("off", 1), ("off", 2), ("off", 3))
PAIRS = ((("on", 1), ("off", 1)), (("off", 1), ("off", 2)), (("off", 1), ("off", 3)))
PLANTS = ("PL-GAIN", "PL-WORSE")
#: review B.3 (MAJOR-3): on the checklist way a plant is paired with OFF-2, ANOTHER run's real answer, never with the
#: OFF-1 answer it was made from (OFF-2 : PL-GAIN, OFF-2 : PL-WORSE); its hit rates are read on the plant's own marks
PLANT_PARTNER = C.PLANT_PARTNER
#: review C.5 (m-5; EVAL.33): a captured answer of these outcome classes (lane A's), or an empty answer, scores
#: completeness 0 by code, is never sent to a grader and takes no plant; its pairs are scored by code; counted per run
NOT_GRADED = frozenset({"abstained", "empty_answer", "missing_transport"})


def unit_bytes(u: Mapping[str, Any]) -> int:
    return len((json.dumps(u, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))


def g1_volume(
    pack: Sequence[Mapping[str, Any]],
    texts: Mapping[str, Mapping[str, Any]],
    *,
    fixed_bytes: int,
    billed_authoring: int,
    approved: int,
    budget: int = C.SHARD_BUDGET,
    outcomes: Mapping[str, str] | None = None,
) -> tuple[list[str], bool]:
    """G-1's lines and whether the grading may be staged. ``texts`` {unit id: lane A's texts row}; ``outcomes`` {unit
    id: lane A's outcome class} (records.jsonl). The plants are measured as OFF-1 (they are built from it after the
    first grade) and paired with OFF-2 (B.3). ``fixed_bytes``: prompt + rubric a shard. A unit of a NOT_GRADED class
    or with an empty answer is scored by code and counted, never rendered (C.5)."""
    cited: list[int] = []
    paired: list[int] = []
    missing = Counter()
    by_code = Counter()
    for r in pack:
        iid = str(r["item_id"])
        ck = r["checklist"]

        def view(
            arm: str, run: int, iid: str = iid
        ) -> tuple[list[str], list[Mapping[str, Any]]] | None:
            uid = f"{iid}|{arm}|{run}"
            t = texts.get(uid)
            if t is None:
                missing[f"{arm}-{run}"] += 1
                return None
            sents = sentences(str(t.get("answer") or ""))
            if not sents or (outcomes or {}).get(uid) in NOT_GRADED:
                by_code[f"{arm}-{run}"] += 1
                return None
            return sents, list(t.get("blocks") or [])

        v = {ar: view(*ar) for ar in REAL_CITED}
        for got in v.values():
            if got is not None:
                cited.append(unit_bytes(cited_view("u", r["question"], got[0], got[1], ck)))
        if v[("off", 1)] is not None:
            for _p in PLANTS:
                cited.append(
                    unit_bytes(
                        cited_view("u", r["question"], v[("off", 1)][0], v[("off", 1)][1], ck)
                    )
                )
        for a, b in PAIRS:
            if v[a] is not None and v[b] is not None:
                paired.append(
                    unit_bytes(paired_view("u", r["question"], v[a][0], v[b][0], ck, 0)[0])
                )
        partner = v[PLANT_PARTNER]
        if v[("off", 1)] is not None and partner is not None:
            for _p in PLANTS:
                paired.append(
                    unit_bytes(
                        paired_view("u", r["question"], partner[0], v[("off", 1)][0], ck, 0)[0]
                    )
                )

    def shards(sizes: Sequence[int]) -> list[list[int]]:
        return SB.pack_by_bytes(
            [(i, s) for i, s in enumerate(sizes)], budget=budget, unit_cap=budget, fixed=fixed_bytes
        )

    sc, sp = shards(cited), shards(paired)
    text_bytes = (sum(cited) + sum(paired)) * C.GRADING_READS + (len(sc) + len(sp)) * fixed_bytes
    tok = text_bytes / 3 * 1.10
    lines = [
        f"G-1 units cited-view {len(cited)} (plants measured as OFF-1) | paired {len(paired)} (plants paired with "
        f"OFF-2) | missing real units {json.dumps(dict(sorted(missing.items())), sort_keys=True)} | scored by code, "
        f"not graded (abstained / empty) {json.dumps(dict(sorted(by_code.items())), sort_keys=True)}",
        f"G-1 bytes cited-view {sum(cited):,} (mean {sum(cited) / max(1, len(cited)):,.0f}) | paired {sum(paired):,} "
        f"(mean {sum(paired) / max(1, len(paired)):,.0f}) | shards at {budget:,} bytes: cited {len(sc)} paired {len(sp)}",
        f"G-1 text volume at {C.GRADING_READS} reads a unit plus {fixed_bytes:,} prompt and rubric bytes a shard: "
        f"{tok:,.0f} tokens",
    ]
    room = approved - billed_authoring
    for m in C.MULTIPLES_ON_RECORD:
        lines.append(
            f"G-1 projection at multiple {m:.2f}: grading {tok * m:,.0f} | with the billed authoring "
            f"{billed_authoring:,}: {tok * m + billed_authoring:,.0f} of {approved:,}"
        )
    go = tok * C.MULTIPLES_ON_RECORD[0] <= room and not missing
    lines.append(
        f"G-1 verdict {'GO' if go else 'STOP'}: grading at the lowest multiple on record {tok * C.MULTIPLES_ON_RECORD[0]:,.0f} "
        f"against the room {room:,} (the approval {approved:,} minus the billed authoring)"
        + ("" if not missing else " | real units missing: no staging")
    )
    return lines, go
