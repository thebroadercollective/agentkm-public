"""Session 115 lane L-KQ row KQ-4 — the SYNTHETIC KQ captures the reader is pinned on (PREREG-kq §7a (ii)).

S1..S8 are probe p04's shapes, built by the SAME code as eval/reports/session-114/lanes/kq/probes/p04_reader_shapes.py
(``question`` / ``hits_for`` / ``scenario``; the fixture runner checks the rows are equal to p04's). S9..S11 are new:
  S9  G3          S1 plus TWO P1 T10 hits whose chunk LEFT the leg's pool (lever class LEFT_POOL): no revert trigger (net > 0,
                  worse 2 < better 30) but P1 lever-class worse 2 > lever_class_worse_max 1 -> KEEP-NO-EVIDENCE
  S10 EMPTY       S1 plus ONE en-ru question on which NO arm's head12 selects anything (every score below tau; no pack item):
                  the label-free exclusion class of PREREG-kq §5 (MAJOR 1) -> excluded by qid, the reading is S1's
  S11 FALL-OPEN   S4 (the random control hits wherever the leg does) but on 20 of the 30 wins KWRandX FELL OPEN (recorded flag
                  ``keyword_llm_fallback:kwrandx:StatementTimeout``) and carries today's arm (a miss), and on one win the LEG
                  fell open (flag ``keyword_llm_fallback:llmkx:...``, a miss): G2 excludes both sides -> KEEP-NO-EVIDENCE;
                  counted, the 20 would read as term-choice wins
No database, no model, no label (the "judgment" is the synthetic relevant chunk).
"""

from __future__ import annotations

import uuid
from typing import Any

REL = 50
TREAT = "LLMKX@5"
ARMS = ("T10", TREAT, "KWRandX@5", "KNear@5", "ORACLE@5")
CELLS = (
    ("en-ru", 36),
    ("en-zh", 12),
    ("en-de", 6),
    ("ru-ru", 3),
    ("zh-zh", 3),
    ("ru-en", 3),
    ("zh-en", 3),
    ("en-en", 6),
)
P04_SCENARIOS = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8")
SCENARIOS = (*P04_SCENARIOS, "S9", "S10", "S11", "S12", "S13")
#: S13 (fill-check r3 NIT 2, the D-KQ-18 recipe): S3 with kq-0001's single judgment stamped OFF-pair (doc_language "de" on an
#: en-ru question) — no ON-PAIR relevant unit: REFUSED, cause no_relevant_unit, on exactly the on_pair cells
S13_OFFPAIR_QID = "kq-0001"
#: S12 (fill-check r2 MAJOR 1): S3 (a P1 REVERT) with ONE lever-only SELECTED chunk left unjudged on the first P1 question —
#: without the refusal the unreadable question silences every trigger and the reading turns KEEP-NO-EVIDENCE
S12_UNJUDGED_QID = "kq-0001"
S10_EMPTY_QID = "kq-0073"
FO_CONTROL = "keyword_llm_fallback:kwrandx:StatementTimeout"
FO_LEVER = "keyword_llm_fallback:llmkx:StatementTimeout"


def _cid(q: str, i: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{q}/{i}"))


def _order(hit: bool) -> list[int]:
    base = [i for i in range(60) if i != REL]
    k = 2 if hit else 20  # head12 = the first 12 of the 40 >= tau
    return base[:k] + [REL] + base[k:]


def question(
    q: str,
    pair: str,
    hits: dict[str, bool],
    *,
    left_pool: frozenset[str] = frozenset(),
    empty: bool = False,
) -> tuple[dict, dict]:
    """p04's question(); ``left_pool`` arms carry NO copy of the relevant chunk in their rerank pool; ``empty`` puts every
    score below tau (no selection at all)."""
    lang = pair.split("-")[1]
    chunks = {
        _cid(q, i): {
            "doc": f"/{q}/doc{i % 7}",
            "doc_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{q}/d{i % 7}")),
            "char_start": i * 100,
            "char_end": i * 100 + 50,
            "language": lang,
            "kind": "text",
        }
        for i in range(60)
    }
    row: dict[str, Any] = {"qid": q, "pair": pair, "chunks": chunks, "arms": {}, "stratum": "kq"}
    for arm in ARMS:
        order = _order(hits[arm])
        if arm in left_pool:
            order = [i for i in order if i != REL]
        row["arms"][arm] = {
            "tau": 0.5,
            "reranked": [
                [_cid(q, i), 0.05 if empty else ((0.9 - k * 0.01) if k < 40 else 0.05)]
                for k, i in enumerate(order)
            ],
            "wire": [_cid(q, i) for i in sorted(order)],
        }
    item = {
        "id": q,
        "pair": pair,
        "judgments": [
            {
                "doc": chunks[_cid(q, REL)]["doc"],
                "char_start": REL * 100,
                "char_end": REL * 100 + 50,
                "grade": 3,
                "doc_language": lang,
                "chunk_kind": "text",
            }
        ],
    }
    return row, item


def _wins(pair: str, j: int) -> bool:
    p1 = pair in ("en-ru", "en-zh")
    return p1 and j < 30 * {"en-ru": 36, "en-zh": 12}.get(pair, 0) // 48 + (
        1 if pair == "en-ru" else 0
    )


def hits_for(name: str, pair: str, j: int) -> dict[str, bool]:
    """p04's hits_for (S1..S8) + S9 / S11."""
    p1 = pair in ("en-ru", "en-zh")
    h: dict[str, bool] = dict.fromkeys(ARMS, False)
    h["ORACLE@5"] = True
    wins = _wins(pair, j)
    if name in ("S1", "S4", "S7", "S9", "S10", "S11") and wins:
        h[TREAT] = True
        h["KWRandX@5"] = name in ("S4", "S11") or (name == "S7" and j % 2 == 0)
    if name == "S5" and p1:
        h = dict.fromkeys(ARMS, True)  # a dict[str, bool] (declared above)
    if name == "S6" and pair == "en-ru" and j < 5:
        h[TREAT] = True
    if name == "S8" and pair == "en-ru" and j == 0:
        h.update({"T10": True, "KWRandX@5": True, "KNear@5": True})
    if name == "S3":
        if p1 and j < 3:
            h.update({"T10": True, "KWRandX@5": True, "KNear@5": True, TREAT: False})
        if pair in ("ru-en", "zh-en"):
            h[TREAT] = True
    if name == "S9" and pair == "en-ru" and j in (30, 31):
        h.update({"T10": True, "KWRandX@5": True, "KNear@5": True, TREAT: False})
    return h


def _s11_flags(pair: str, j: int) -> tuple[list[str], bool, bool]:
    """(flags, control misses, lever misses) for S11: the first 20 en-ru wins -> the control fell open; the first en-zh win
    -> the lever fell open."""
    if pair == "en-ru" and _wins(pair, j) and j < 20:
        return [FO_CONTROL], True, False
    if pair == "en-zh" and j == 0:
        return [FO_LEVER], False, True
    return [], False, False


S11_LEVER_FO_QID = "kq-0037"  # the first en-zh question (36 en-ru precede it)


def scenario_rows(name: str) -> tuple[list[dict], dict]:
    rows, pack, k = [], {}, 0
    for pair, n in CELLS:
        for j in range(n):
            k += 1
            h = hits_for(name, pair, j)
            flags: list[str] = []
            if name == "S11":
                flags, ctrl_miss, lever_miss = _s11_flags(pair, j)
                if ctrl_miss:
                    h["KWRandX@5"] = False
                if lever_miss:
                    h[TREAT] = False
            left = (
                frozenset({TREAT})
                if name == "S9" and pair == "en-ru" and j in (30, 31)
                else frozenset()
            )
            r, it = question(f"kq-{k:04d}", pair, h, left_pool=left)
            if flags:
                r["flags"] = flags
            rows.append(r)
            pack[r["qid"]] = it
    if name == "S10":
        k += 1
        r, _it = question(f"kq-{k:04d}", "en-ru", dict.fromkeys(ARMS, False), empty=True)
        assert r["qid"] == S10_EMPTY_QID
        rows.append(r)  # NO pack item: no arm selected anything, so nothing was pooled or judged
    return rows, pack


def scenario(name: str) -> tuple[list[dict], dict, set[tuple[str, str]]]:
    rows, pack = scenario_rows("S3" if name in ("S12", "S13") else name)
    if name == "S13":
        pack[S13_OFFPAIR_QID]["judgments"][0]["doc_language"] = "de"
    judged = {(r["qid"], c) for r in rows for c in r["chunks"] if r["qid"] in pack}
    if name == "S12":
        # the treatment misses on kq-0001 (S3): its head12 = base[:12]; the base (a hit) holds base[:11] + REL, so base[11]
        # is selected by the LEVER ONLY — drop its judged row
        base = [i for i in range(60) if i != REL]
        judged.discard((S12_UNJUDGED_QID, _cid(S12_UNJUDGED_QID, base[11])))
    return rows, pack, judged


def groupings() -> dict[str, Any]:
    import oi341x_fliprules as fr

    return {fr.FAMILY_COLLAPSED: fr.identity_groups}
