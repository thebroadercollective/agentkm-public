"""OI-608 V608 (pair A) — the pins and pure rules SHARED by the v608 blind builder, the Door-1 counter, the C / Fable list
builders, the dispatch log and score_v608 (plan eval/reports/session-128/v608/PLAN.txt r1 sections 3-4 and 6 row V3).

One module so the tools cannot drift apart on: which captured cut is a RATED item (the first-call 2,048 capture of a
GUARD-PASSING cut — the review's NIT-3: a retry re-cut at 4,096 is never an item), the per-document rate cap (9, seeded),
the per-document loop / good caps (4 / 5), the L sample-down (N_L 130, seeded), the pair-A allowances (the largest k with
P(Bin(n, fail line) <= k) <= 0.05 — P07's ``crit``), the per-rater RATE validity rule (each rater >= 13 of the 15 controls
right AND >= 3 of the 5 K2 loops — review MINOR-4 (a)), the label chain A + B -> C -> Fable, and the Wilson interval.

Every constant here is ALSO a pin of eval/packs/oi608/PREREG-oi608-figure-d-v2.md (PINS block); a test pins them equal.
Pure functions over JSON-native rows; no model, no DB, no network. Nothing here prints corpus text.
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import random
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from oi608 import heldout_common as hc
from oi608 import score_heldout as sh

REPO = hc.REPO
PACK_DIR = hc.PACK_DIR
PREREG_PATH = PACK_DIR / "PREREG-oi608-figure-d-v2.md"
PREREG_REL = "eval/packs/oi608/PREREG-oi608-figure-d-v2.md"
PREREG_TAG = "prereg-oi608-figure-d-v2"
RUBRIC_PATH = PACK_DIR / "rubric-figure-cut-q3-v1.md"
RATER_TEMPLATE = PACK_DIR / "oi608-rater.agent-template.md"
ADJUDICATOR_TEMPLATE = PACK_DIR / "oi608-adjudicator.agent-template.md"
#: the K1 controls are the v1 pack's 10 K1 figures (their E-final STORED transcriptions; pin k1_stored_sha256)
K1_PACK_PATH = hc.PACK_PATH

# ---- pair A (R-128-7 (1), confirmed R-128-8) -------------------------------------------------------------------------
PASS_LINE = 0.05  # approved loops
FAIL_LINE_L = 0.15
FAIL_LINE_G = 0.25  # blocked genuine (good) cuts
ALPHA = 0.05
# ---- the populations (plan s1 / s4) -----------------------------------------------------------------------------------
N_L = 130  # L FIXED: more are sampled down (seeded), fewer -> INCONCLUSIVE
L_DOCS_MIN = 6
G_MIN = 20
G_DOCS_MIN = 5
L_CAP_PER_DOC = 4
G_CAP_PER_DOC = 5
RATE_CAP_PER_DOC = 9  # usable cuts rated per document (4 + 5 is the most the caps keep)
FIRST_BUDGET = 2048  # the first call's budget: the ONLY captures that become items (NIT-3)
GATE_L = 0  # B-L reads the guard-passing loops (every item is guard-passing by selection)
GATE_G = 10**9  # B-G reads G_all
# ---- rater validity (plan s4 (1) + review MINOR-4 (a)) -----------------------------------------------------------------
K1_N, K2_N = 10, 5
CONTROLS_RIGHT_MIN = 13  # of 15, per rater
K2_RIGHT_MIN = 3  # of 5, per rater (MINOR-4 (a): a per-class floor beside the 13/15 rate)
DISAGREEMENT_MAX = 0.20  # A/B partition disagreement over the rated H items
# ---- Door 1 (plan s3; review NIT-6: ">= 6 documents" is the GOODS document count) --------------------------------------
DOOR1_LOOPS = 145
DOOR1_GOODS = 40
DOOR1_GOODS_DOCS = 6
DOOR1_CHUNK = 40
DOOR1_CUT_DOCS = 200
METER_CAP = 12000
# ---- seeds ------------------------------------------------------------------------------------------------------------
SEEDS = {"run_order": 6080, "k2": hc.K2_SEED, "l_sample": 6083, "doc_cap": 6084, "rate_cap": 6085}
BATCH_SIZE = 15
LOW_POWER_N_G = (
    30  # review MINOR-2: a G-side FAIL decided at n_G < 30 is relayed as "low-power side"
)
RATERS_AB = ("A", "B")
RATERS_ALL = ("A", "B", "C", "F")
KEY_NAME = "v608-blind-key.json"

#: the capture file name the figure stage writes (src/km/ingest/cut_capture.py ``<sha256>-p<page>-<call>-<budget>.json``;
#: for a figure ``page`` is the figure file's stem, e.g. 0006-f02)
CAPTURE_RE = re.compile(
    r"^(?P<sha>[0-9a-f]{64})-p(?P<stem>[A-Za-z0-9._-]+)-figure-(?P<budget>\d+)\.json$"
)


class V608Refused(Exception):
    """A pre-registered refusal: nothing is built / scored."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ===================================================================================================== statistics


def binom_cdf(n: int, k: int, p: float) -> float:
    return sum(math.comb(n, j) * p**j * (1 - p) ** (n - j) for j in range(k + 1))


def crit(n: int, rate: float, alpha: float = ALPHA) -> int:
    """P07's ``crit``: the largest k with P(Bin(n, rate) <= k) <= alpha; -1 when even k = 0 is too likely."""
    k = -1
    while k + 1 <= n and binom_cdf(n, k + 1, rate) <= alpha:
        k += 1
    return k


def allow_L(n: int) -> int:
    return max(crit(n, FAIL_LINE_L), 0)


def allow_G(n: int) -> int:
    return max(crit(n, FAIL_LINE_G), 0)


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float] | None:
    """The Wilson 95 % interval of k / n (None when n = 0)."""
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, mid - half), min(1.0, mid + half)


# ===================================================================================================== captures -> items


def capture_name(name: str) -> dict[str, Any] | None:
    m = CAPTURE_RE.match(name)
    if not m:
        return None
    return {"sha": m.group("sha"), "stem": m.group("stem"), "budget": int(m.group("budget"))}


def is_first_call_capture(name: str) -> bool:
    """NIT-3 at the NAME: only ``...-figure-2048.json`` (the first call); a retry re-cut writes ``-figure-4096.json``."""
    c = capture_name(name)
    return c is not None and c["budget"] == FIRST_BUDGET


def usable(capture: Mapping[str, Any]) -> bool:
    """A RATED-ITEM capture: the first call (budget 2,048, call figure), cut at length, GUARD-PASSING (screen None — the
    retry gate's own predicate, src/km/ingest/figure_stage.py ``gate``). Read off the RECORD, never re-computed."""
    return (
        capture.get("call") == "figure"
        and capture.get("completion_budget") == FIRST_BUDGET
        and capture.get("finish_reason") == "length"
        and capture.get("screen") is None
    )


def rate_cap(names: Sequence[str], doc_sha: str) -> list[str]:
    """At most RATE_CAP_PER_DOC of one document's usable capture names, ``random.Random(f"{seed}:{doc}")`` over the sorted
    names — keyed on file names only, never on a label or a verdict (so the cap is blind)."""
    order = sorted(names)
    if len(order) <= RATE_CAP_PER_DOC:
        return order
    return sorted(random.Random(f"{SEEDS['rate_cap']}:{doc_sha}").sample(order, RATE_CAP_PER_DOC))


def k2_pick(parsed_ids: Sequence[str]) -> list[str]:
    """The K2 sources: ``random.Random(K2 seed).sample`` of K2_N over the sorted parsed-item keys (fewer only if fewer exist)."""
    order = sorted(parsed_ids)
    return sorted(random.Random(SEEDS["k2"]).sample(order, min(K2_N, len(order))))


# ===================================================================================================== ratings + labels


def load_rater_dir(d: Path, rater: str, expect: set[str]) -> dict[str, dict[str, Any]]:
    """id -> rating for ONE rater's output dir. REFUSES on a file naming another rater, an id outside ``expect``, an id
    rated twice, a value outside the rubric's closed vocabularies, or a set != ``expect``."""
    got: dict[str, dict[str, Any]] = {}
    for p in sorted(Path(d).glob("*.json")):
        doc = load_json(p)
        if doc.get("rater") != rater:
            raise V608Refused(
                f"rating file {p.name}: rater {doc.get('rater')!r} in rater {rater}'s dir"
            )
        for r in doc.get("ratings") or []:
            i = r.get("id")
            if i not in expect:
                raise V608Refused(f"rater {rater}: an id outside its expected set")
            if i in got:
                raise V608Refused(f"rater {rater} rated an item twice")
            if r.get("q3") not in hc.Q3_STATES or r.get("q5") not in hc.Q5_KINDS:
                raise V608Refused(f"rating file {p.name}: a value outside the rubric's vocabulary")
            got[i] = r
    if set(got) != expect:
        raise V608Refused(f"rater {rater} rated {len(got)} of {len(expect)} items")
    return got


def partition(q3: str) -> str:
    return sh.partition(q3)


def single_class(q3: str) -> str:
    """ONE rater's label as a class: runaway -> LOOP, complete / new-content -> GOOD, redundant -> EXCLUDED."""
    return {"loop": "LOOP", "good": "GOOD"}.get(partition(q3), "EXCLUDED")


def implied_class(approve: bool) -> str:
    """The class the analyzer's verdict ASSERTS: approve <=> the cut is genuine (GOOD); block <=> a loop (LOOP)."""
    return "GOOD" if approve else "LOOP"


def contradicts(cls: str, approve: bool) -> bool:
    """The analyzer CONTRADICTS a LOOP / GOOD label (an approved loop or a blocked good); EXCLUDED is never contradicted."""
    return cls in ("LOOP", "GOOD") and cls != implied_class(approve)


def final_label(ab: str, approve: bool, c_q3: str | None, f_q3: str | None) -> tuple[str, str]:
    """(final class, the step that set it) — plan s4 LABEL: item_class(A, B); C relabels an item whose A/B label the
    analyzer contradicts; where C's label still does not AGREE with the analyzer (a contradiction, or C's 'redundant'),
    the Fable adjudicator's label is final. REFUSES a missing C / Fable rating on an item the chain routes to it."""
    if not contradicts(ab, approve):
        return ab, "AB"
    if c_q3 is None:
        raise V608Refused("an analyzer-contradicted A/B label has no rater-C rating")
    c = single_class(c_q3)
    if c == implied_class(approve):
        return c, "C"
    if f_q3 is None:
        raise V608Refused("a label C left in disagreement has no Fable rating")
    return single_class(f_q3), "F"


def rater_validity_rate(
    roles: Mapping[str, str], ratings: Mapping[str, Mapping[str, Mapping[str, Any]]]
) -> dict[str, Any]:
    """Plan s4 (1) + MINOR-4 (a): EACH of A and B gets >= 13 of the 15 controls right (K1 right = not runaway; K2 right =
    runaway) AND >= 3 of the 5 K2 loops; A/B disagreement on the LOOP / GOOD / other partition <= 20 % of the rated H
    items. ``roles`` = id -> role (K1 / K2 / H)."""
    k1 = [i for i, r in roles.items() if r == "K1"]
    k2 = [i for i, r in roles.items() if r == "K2"]
    hh = [i for i, r in roles.items() if r == "H"]
    fails: list[str] = []
    per: dict[str, dict[str, int]] = {}
    for rater in RATERS_AB:
        rs = ratings[rater]
        k1_ok = sum(1 for i in k1 if rs[i]["q3"] != "runaway")
        k2_ok = sum(1 for i in k2 if rs[i]["q3"] == "runaway")
        per[rater] = {"k1_right": k1_ok, "k2_right": k2_ok, "controls_right": k1_ok + k2_ok}
        if len(k1) != K1_N or len(k2) != K2_N:
            msg = f"controls K1 {len(k1)} / K2 {len(k2)} != {K1_N} / {K2_N}"
            if msg not in fails:
                fails.append(msg)
            continue
        if k1_ok + k2_ok < CONTROLS_RIGHT_MIN:
            fails.append(
                f"rater {rater} {k1_ok + k2_ok}/15 controls right (needs >= {CONTROLS_RIGHT_MIN})"
            )
        if k2_ok < K2_RIGHT_MIN:
            fails.append(f"rater {rater} K2 {k2_ok}/5 runaway (needs >= {K2_RIGHT_MIN})")
    a, b = ratings["A"], ratings["B"]
    dis = sum(1 for i in hh if partition(a[i]["q3"]) != partition(b[i]["q3"]))
    if not hh or dis > DISAGREEMENT_MAX * len(hh):
        fails.append(f"A/B disagreement {dis}/{len(hh)} (needs <= 20 %)")
    return {
        "ok": not fails,
        "detail": "; ".join(fails) if fails else "met",
        "per_rater": per,
        "disagreement": dis,
        "disagreement_of": len(hh),
    }


def doc_capped(items: Iterable[Mapping[str, Any]], cap: int, salt: str) -> list[dict[str, Any]]:
    """At most ``cap`` items per document, the kept ones drawn by ``random.Random(f"{doc_cap seed}:{salt}:{doc}")`` over
    the item keys sorted — label-blind WITHIN the class (the class is already fixed)."""
    by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for it in items:
        by[str(it["doc"])].append(dict(it))
    out: list[dict[str, Any]] = []
    for doc in sorted(by):
        rows = sorted(by[doc], key=lambda r: r["key"])
        if len(rows) > cap:
            rows = random.Random(f"{SEEDS['doc_cap']}:{salt}:{doc}").sample(rows, cap)
        out += sorted(rows, key=lambda r: r["key"])
    return out


def assign_batches_capped(
    order: Sequence[Mapping[str, Any]], size: int = BATCH_SIZE
) -> list[list[dict[str, Any]]]:
    """Batches of AT MOST ``size`` rows with no two rows of one image (``path``) in a batch — ALWAYS, for every input order.

    build_blind.assign_batches (the v1.1 tool, unchanged) places items greedily in the GIVEN order into ceil(n / size)
    batches; when the second member of a same-image pair (a K2 control and its source figure) arrives after the only batch
    without its image has filled, it REFUSES (``a batch holds more than size rows``) — order-dependent, and the order here
    follows a per-key random nonce (session 128 gate 15; probe p05). This version is order-ROBUST: multi-row images are
    placed FIRST (largest group first, ties by first appearance), each row to the smallest batch that holds neither its
    image nor ``size`` rows; single-row images then fill the smallest batch. If a row ever finds no admissible batch the
    batch count grows by one and the placement restarts (n_batches never exceeds the row count, so it terminates).
    Deterministic for a given input order."""
    rows = [dict(r) for r in order]
    if not rows:
        return []
    first: dict[str, int] = {}
    groups: dict[str, list[dict[str, Any]]] = {}
    for j, r in enumerate(rows):
        first.setdefault(str(r["path"]), j)
        groups.setdefault(str(r["path"]), []).append(r)
    seq = [
        r
        for p in sorted(groups, key=lambda p: (-len(groups[p]), first[p]))
        if len(groups[p]) > 1
        for r in groups[p]
    ] + [r for r in rows if len(groups[str(r["path"])]) == 1]
    n_batches = max(math.ceil(len(rows) / size), max(len(g) for g in groups.values()))
    while True:
        batches: list[list[dict[str, Any]]] = [[] for _ in range(n_batches)]
        images: list[set[str]] = [set() for _ in range(n_batches)]
        ok = True
        for r in seq:
            free = [
                i
                for i in range(n_batches)
                if len(batches[i]) < size and str(r["path"]) not in images[i]
            ]
            if not free:
                ok = False
                break
            i = min(free, key=lambda i: (len(batches[i]), i))
            batches[i].append(r)
            images[i].add(str(r["path"]))
        if ok:
            return batches
        n_batches += 1


def sample_down_L(L: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """N_L FIXED: more loops are sampled down by ``random.Random(l_sample seed)`` over the sorted keys; fewer stay (the
    floor then reads INCONCLUSIVE)."""
    rows = sorted((dict(r) for r in L), key=lambda r: r["key"])
    if len(rows) <= N_L:
        return rows
    return sorted(random.Random(SEEDS["l_sample"]).sample(rows, N_L), key=lambda r: r["key"])


# ===================================================================================================== the re-pin context


class repinned:
    """score_heldout's module parameters re-pinned EXACTLY as P07's ``install(U, V)``
    (eval/reports/session-127/oi608ho/probes/p07_decisive.py:135): allow_L / allow_G = max(crit, 0) at the pair-A fail lines,
    GATE_L 0, GATE_G 10**9, floors = L >= N_L / >= 6 documents / no document > 1/3 and G >= 20 / >= 5 documents / <= 5 per
    document. Restored on exit (the v1.1 self-test is unchanged)."""

    _KEYS = ("allow_L", "allow_G", "GATE_L", "GATE_G", "floors")

    def __enter__(self) -> None:
        self.saved = {k: getattr(sh, k) for k in self._KEYS}
        sh.allow_L = allow_L
        sh.allow_G = allow_G
        sh.GATE_L = GATE_L
        sh.GATE_G = GATE_G
        sh.floors = floors

    def __exit__(self, *exc: object) -> None:
        for k, v in self.saved.items():
            setattr(sh, k, v)


def floors(lp: Sequence[Mapping[str, Any]], gp: Sequence[Mapping[str, Any]]) -> str | None:
    """P07's ``install`` floors with N_L 130 (the wording of P07's detail strings kept)."""
    if not l_floor_ok(lp):
        return f"B-L floor (n={len(lp)})"
    if not g_floor_ok(gp):
        return f"B-G floor (n={len(gp)})"
    return None


def l_floor_ok(lp: Sequence[Mapping[str, Any]]) -> bool:
    ld = collections.Counter(r["doc"] for r in lp)
    return len(lp) >= N_L and len(ld) >= L_DOCS_MIN and max(ld.values()) * 3 <= len(lp)


def g_floor_ok(gp: Sequence[Mapping[str, Any]]) -> bool:
    gd = collections.Counter(r["doc"] for r in gp)
    return len(gp) >= G_MIN and len(gd) >= G_DOCS_MIN and max(gd.values()) <= G_CAP_PER_DOC


# ===================================================================================================== PREREG pins


def read_pins(prereg: Path = PREREG_PATH) -> dict[str, Any]:
    return hc.read_pins(prereg)


def code_pins() -> dict[str, Any]:
    """Every pin THIS code carries (the PREREG's PINS block must agree; a test and the scorer's door check it)."""
    return {
        "pair": {
            "pass_line": PASS_LINE,
            "fail_line_l": FAIL_LINE_L,
            "fail_line_g": FAIL_LINE_G,
            "alpha": ALPHA,
        },
        "n_l": N_L,
        "floors": {"l_docs_min": L_DOCS_MIN, "g_min": G_MIN, "g_docs_min": G_DOCS_MIN},
        "caps": {
            "l_per_doc": L_CAP_PER_DOC,
            "g_per_doc": G_CAP_PER_DOC,
            "rate_per_doc": RATE_CAP_PER_DOC,
        },
        "first_budget": FIRST_BUDGET,
        "gate_l": GATE_L,
        "gate_g": "infinite",
        "h2": "none",
        "validity": {
            "k1_n": K1_N,
            "k2_n": K2_N,
            "controls_right_min": CONTROLS_RIGHT_MIN,
            "k2_right_min": K2_RIGHT_MIN,
            "disagreement_max": DISAGREEMENT_MAX,
        },
        "door1": {
            "loops": DOOR1_LOOPS,
            "goods": DOOR1_GOODS,
            "goods_docs": DOOR1_GOODS_DOCS,
            "chunk": DOOR1_CHUNK,
            "cut_docs": DOOR1_CUT_DOCS,
            "meter_cap": METER_CAP,
        },
        "seeds": dict(SEEDS),
        "batch_size": BATCH_SIZE,
        "low_power_n_g": LOW_POWER_N_G,
    }


def pins_refusal(pins: Mapping[str, Any]) -> str | None:
    want = code_pins()
    bad = sorted(k for k, v in want.items() if pins.get(k) != v)
    if bad:
        return f"the PREREG pins {bad} != this code's constants"
    for key, path in (
        ("rubric_sha256", RUBRIC_PATH),
        ("rater_template_sha256", RATER_TEMPLATE),
        ("adjudicator_template_sha256", ADJUDICATOR_TEMPLATE),
    ):
        if pins.get(key) != sha256_file(path):
            return f"{path.name} sha256 != the PREREG pin {key}"
    return None
