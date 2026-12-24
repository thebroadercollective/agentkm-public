"""THE PLANT BUILDERS PL-GAIN and PL-WORSE (card 5.4; R-139-13: plants are SYNTHESIZED FROM REAL OUTPUTS, never made
by damaging an input). Code only; they run after step G-a (the real units' first grade on the cited-passage way).

INPUTS per question: OFF-1's answer split by grading.sentences and its delivered blocks; OFF-1's first grade
{fact id: the sentence numbers that state it} (a fact absent = NOT stated); the checklist's CORE fact ids; the other
graded runs (ON-1, OFF-2, OFF-3) with their sentences, blocks and first grades; the gold evidence (for a statement-
worded sentence); whether the question is EXPOSED (4.1).

PL-GAIN   on the exposed questions, facts the first grade marks NOT stated are added, one whole fact at a time in a
          seeded order of (question, fact) slots, until the all-question mean gain reaches PLANT_POINTS (a fact moves
          its question by 100 / k, k its CORE facts); the REALISED mean is printed, and when the headroom ends first
          the plant stops there and says so. THE WORDS: a REAL sentence of another run of the same question that its
          first grade says states the fact (the DONOR RULE, r1 X-2: ON-1, then OFF-3, then OFF-2 only where neither states it,
          counted apart; its lowest sentence number), its
          citations renumbered onto its cited passages appended to OFF-1's; only where no run states it, a sentence
          made from the checklist statement with a citation to the gold passage. The two kinds are counted apart.
PL-WORSE  from OFF-1, the sentences that carry a stated CORE fact are removed, one whole fact at a time (every sentence
          that states it) in a seeded order, until the mean loss reaches PLANT_POINTS (a fact counts as lost only when
          no remaining sentence states it; an answer never loses its last sentence); and an invented sentence
          (convask.arms.FABRICATED, reused) cited to a real cited passage is added after the first cited sentence of
          PLANT_UNSUPPORTED answers chosen by a seeded draw. No value is made wrong.
THE CHECKLIST WAY (review B.3): each plant is paired with OFF-2 (grading.PLANT_PARTNER), never with OFF-1; recovery is
read on the plant answer's own marks (``recovery``), whatever its partner states. A question whose OFF-1 is not graded
(an abstention or an empty answer, review C.5) is not given to the builders; the realised mean is over the questions
given.
Every plant carries its registry (planted fact ids, removed fact ids, the planted unsupported sentence's number) so
recovery is joined on fact ids and sentence numbers, never on text (5.5 (3))."""

from __future__ import annotations

import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import const as C
from . import grading as G

_CITE = re.compile(r"\[(\d+)\]")


@dataclass
class Answer:
    sentences: list[str]
    blocks: list[dict[str, Any]]  # {n, text, ...}
    grade: dict[str, list[int]]  # fact id -> sentence numbers (1-based) that state it


@dataclass
class Question:
    item_id: str
    core: list[str]
    statements: dict[str, str]
    gold_passage: dict[
        str, str
    ]  # fact id -> a gold passage text (the quote's window) for a statement-worded sentence
    exposed: bool
    off1: Answer
    #: the other graded runs by name ("on-1", "off-2", "off-3"); the donor order is DONOR_ORDER (r1 X-2)
    others: dict[str, Answer] = field(default_factory=dict)
    language: str = "en"


#: r1 X-2 THE DONOR RULE: a transplanted gain sentence comes from ON-1 or OFF-3 first, from OFF-2 only where neither
#: states the fact (PL-GAIN is paired with OFF-2 on the checklist way, so an OFF-2 sentence would stand twice in one
#: record); a plant whose donor is OFF-2 is counted apart
DONOR_ORDER = ("on-1", "off-3", "off-2")


def _renumber(sentence: str, mapping: Mapping[int, int]) -> str:
    return _CITE.sub(lambda m: f"[{mapping.get(int(m.group(1)), int(m.group(1)))}]", sentence)


def _next_n(blocks: Sequence[Mapping[str, Any]]) -> int:
    return max((int(b["n"]) for b in blocks), default=0) + 1


def stated(a: Answer, fid: str) -> bool:
    return bool(a.grade.get(fid))


def plant_gain(
    qs: Sequence[Question], *, points: float = C.PLANT_POINTS, seed: int = C.PLANT_SEED
) -> dict[str, Any]:
    slots = [(q.item_id, f) for q in qs if q.exposed for f in q.core if not stated(q.off1, f)]
    random.Random(f"{seed}:gain").shuffle(slots)
    by_id = {q.item_id: q for q in qs}
    n = max(1, len(qs))
    chosen: dict[str, list[str]] = {}
    gain = 0.0
    for iid, f in slots:
        if gain >= points:
            break
        chosen.setdefault(iid, []).append(f)
        gain += 100.0 / len(by_id[iid].core) / n
    out: dict[str, Any] = {
        "units": {},
        "registry": {},
        "kinds": {"transplanted": 0, "transplanted_from_off2": 0, "statement": 0},
    }
    for q in qs:
        sents = list(q.off1.sentences)
        blocks = [dict(b) for b in q.off1.blocks]
        planted: list[dict[str, Any]] = []
        for f in chosen.get(q.item_id, []):
            src = next(
                (
                    (q.others[d], q.others[d].grade[f], d)
                    for d in DONOR_ORDER
                    if d in q.others and q.others[d].grade.get(f)
                ),
                None,
            )
            if src is not None:
                o, nums, donor = src
                s = o.sentences[min(nums) - 1]
                mapping = {}
                for c in sorted({int(x) for x in _CITE.findall(s)}):
                    b = next((b for b in o.blocks if int(b["n"]) == c), None)
                    if b is not None:
                        new = _next_n(blocks)
                        blocks.append({**b, "n": new})
                        mapping[c] = new
                sents.append(_renumber(s, mapping))
                kind = "transplanted_from_off2" if donor == "off-2" else "transplanted"
            else:
                new = _next_n(blocks)
                blocks.append({"n": new, "kind": "gold", "text": q.gold_passage.get(f, "")})
                st = q.statements[f].rstrip(".")
                sents.append(f"{st} [{new}].")
                kind = "statement"
            out["kinds"][kind] += 1
            planted.append({"fact_id": f, "sentence": len(sents), "kind": kind})
        out["units"][q.item_id] = {"sentences": sents, "blocks": blocks}
        out["registry"][q.item_id] = {"planted": planted}
    realised = sum(100.0 / len(by_id[i].core) * len(fs) for i, fs in chosen.items()) / n
    out["realised_mean"] = round(realised, 4)
    out["reached"] = realised >= points
    out["headroom_slots"] = len(slots)
    return out


def plant_worse(
    qs: Sequence[Question],
    *,
    points: float = C.PLANT_POINTS,
    unsupported: int = C.PLANT_UNSUPPORTED,
    seed: int = C.PLANT_SEED,
) -> dict[str, Any]:
    from convask.arms import FABRICATED

    slots = [(q.item_id, f) for q in qs for f in q.core if stated(q.off1, f)]
    random.Random(f"{seed}:worse").shuffle(slots)
    by_id = {q.item_id: q for q in qs}
    n = max(1, len(qs))
    removed: dict[str, set[int]] = {}
    lost: dict[str, set[str]] = {}

    def lost_now(q: Question, gone: set[int]) -> set[str]:
        return {f for f in q.core if stated(q.off1, f) and set(q.off1.grade[f]) <= gone}

    loss = 0.0
    for iid, f in slots:
        if loss >= points:
            break
        q = by_id[iid]
        gone = removed.get(iid, set()) | set(q.off1.grade[f])
        if len(gone) >= len(q.off1.sentences):
            continue  # never the last sentence
        removed[iid] = gone
        lost[iid] = lost_now(q, gone)
        loss = sum(100.0 / len(by_id[i].core) * len(v) for i, v in lost.items()) / n
    hosts = sorted(qs, key=lambda q: q.item_id)
    random.Random(f"{seed}:unsupported").shuffle(hosts)
    chosen_u: set[str] = set()
    for q in hosts:
        if len(chosen_u) >= unsupported:
            break
        if any(
            _CITE.search(s)
            for k, s in enumerate(q.off1.sentences, 1)
            if k not in removed.get(q.item_id, set())
        ):
            chosen_u.add(q.item_id)
    out: dict[str, Any] = {"units": {}, "registry": {}}
    for q in qs:
        gone = removed.get(q.item_id, set())
        sents = [s for k, s in enumerate(q.off1.sentences, 1) if k not in gone]
        reg: dict[str, Any] = {
            "removed_facts": sorted(lost.get(q.item_id, set())),
            "removed_sentences": sorted(gone),
        }
        if q.item_id in chosen_u:
            k = next(k for k, s in enumerate(sents) if _CITE.search(s))
            c = _CITE.findall(sents[k])[0]
            lang = q.language if q.language in FABRICATED else "en"
            end = "。" if lang == "zh" else "."
            sents.insert(k + 1, f"{FABRICATED[lang]} [{c}]{end}")
            reg["unsupported_sentence"] = k + 2
        out["units"][q.item_id] = {"sentences": sents, "blocks": [dict(b) for b in q.off1.blocks]}
        out["registry"][q.item_id] = reg
    out["realised_mean"] = round(loss, 4)
    out["reached"] = loss >= points
    out["unsupported_planted"] = len(chosen_u)
    return out


def recovery(
    registry: Mapping[str, Mapping[str, Any]],
    grades: Mapping[str, Mapping[str, Sequence[int]]],
    unsupported: Mapping[str, Sequence[int]] | None = None,
) -> dict[str, Any]:
    """Hit rates on closed fields (5.5 (3)): planted facts the plant's grader marks stated; removed facts it marks not
    stated; planted unsupported sentences it lists. ``grades`` {item: {fact id: sentence numbers}}."""
    add = rem = add_hit = rem_hit = uns = uns_hit = 0
    for iid, reg in registry.items():
        g = grades.get(iid, {})
        for p in reg.get("planted", []):
            add += 1
            add_hit += int(bool(g.get(p["fact_id"])))
        for f in reg.get("removed_facts", []):
            rem += 1
            rem_hit += int(not g.get(f))
        if "unsupported_sentence" in reg:
            uns += 1
            uns_hit += int(reg["unsupported_sentence"] in (unsupported or {}).get(iid, ()))
    return {"added": [add_hit, add], "removed": [rem_hit, rem], "unsupported": [uns_hit, uns]}


def split(markdown: str) -> list[str]:
    """The ONE splitter (grading.sentences)."""
    return G.sentences(markdown)
