"""THE ZERO-COST SIMULATIONS of CARD-E2F r2 (C1, C3, C4 and step 2b's option (b)), on a BUILT kit's real structure.
No model, no database, no network. Counts and rates of SYNTHESIZED readers only (R-139-13); never an id or a text.

STRUCTURE  the registry of a cal_label_kit build (today's kit: 474 targets, 40 pos, 32 neg_off, 40 or 80 neg_topic, 4
           shards = the lanes of both reads, rule.same_lane_deals).
TRUTH      targets by the session-113 reading carried over by (item, rank): today's target of an item at rank k answers
           when the s113 target of the SAME item at rank k was read fully / partly (the 158 items are the same; 26
           target records over 16 items); pos answer; neg_off do not; neg_topic do not, except a construction-error
           share w_nt (s113: 11 of 40; 0.40 the pessimistic case) drawn afresh each replicate; topic-matched records =
           the targets of topic_adjacent items and every neg_topic control.
READERS    as PREP-E2F's tools/e2f_probes.py: symmetric error p_err; a topicality rate b on topic-matched records whose
           truth is "does not answer", independent between reads or SHARED (a property of the record under the
           model: both reads, the repair and the third read misread the same records); lazy / eager / random.
ADJUDICATOR independent, error 0.03; or sharing a fraction s_adj of the readers' shared misreads (REVIEW-E2F2 S7).
The rule is rule.score; a verdict at another neg_topic read floor is rule.verdict_at on the same result (exact).

  python -m e2fkit.sim optb --registry R_B --registry-a R_A --s113 MAIN --reps N --floors 0.80,0.825,...
  python -m e2fkit.sim c4   --registry R_B --s113 MAIN --reps N --floor-nt F
  python -m e2fkit.sim c3   --registry R_B --s113 MAIN --floor-nt F
  python -m e2fkit.sim c1   --registry R_B --s113 MAIN --floor-nt F
Heavy runs inside a capped scope (BG.19); KM_SIM_PROCS (<= 8) processes over cells; output byte-deterministic."""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from . import rule as R
from .common import read_jsonl

S113 = "eval/reports/session-113/lanes/cal/run"
ADJ_ERR = 0.03


def lab_of(ans: bool, rng: random.Random | None = None) -> str:
    if not ans:
        return "not_at_all"
    return "partly" if rng is None or rng.random() < 0.5 else "fully"


def item_kinds(main: Path) -> dict[str, str]:
    kinds: dict[str, str] = {}
    for pack in ("surge", "surge-zh"):
        for it in read_jsonl(main / f"eval/real/gold/{pack}/items.jsonl"):
            kinds[f"{pack}:{it['id']}"] = it.get("unanswerable_kind") or "answerable"
    return kinds


def s113(main: Path) -> tuple[dict[str, Any], dict[str, str], set[str]]:
    lo = main / S113 / "local-only"
    reg = json.loads((lo / "kit-registry/registry.json").read_text(encoding="utf-8"))
    lab: dict[str, str] = {}
    for p in sorted((lo / "labels").glob("shard-*.labels.jsonl")):
        for x in read_jsonl(p):
            lab[x["rid"]] = x["label"]
    excl = set(
        json.loads((main / S113 / "kit/control-exclusions.json").read_text(encoding="utf-8"))
    )
    return reg, lab, excl


def world(registry_path: Path, main: Path) -> dict[str, Any]:
    """Today's structure with the carried-over s113 truth (module doc)."""
    reg: dict[str, Any] = json.loads(registry_path.read_text(encoding="utf-8"))
    sreg, slab, _ = s113(main)
    ans_at = {
        (v["item_id"], v["rank"]): slab[rid] in R.ANSWERS
        for rid, v in sreg.items()
        if v["kind"] == "target"
    }
    kinds = item_kinds(main)
    truth: dict[str, bool] = {}
    topic: set[str] = set()
    for rid, v in reg.items():
        k = v["kind"]
        if k == "target":
            truth[rid] = ans_at[(v["item_id"], v["rank"])]
            if kinds[v["item_id"]] == "topic_adjacent":
                topic.add(rid)
        elif k == "pos":
            truth[rid] = True
        elif k == "neg_off":
            truth[rid] = False
        else:
            truth[rid] = False
            topic.add(rid)
    return {"reg": reg, "truth": truth, "topic": topic}


class Reader:
    """A synthesized reader (module doc)."""

    def __init__(
        self,
        truth: Mapping[str, bool],
        topic: set[str],
        *,
        p_err: float = 0.0,
        b: float = 0.0,
        mode: str = "model",
        seed: object = 0,
        pos_wrong: set[str] | None = None,
        shared: bool = False,
    ) -> None:
        self.truth, self.topic, self.p_err, self.b, self.mode, self.seed = (
            truth,
            topic,
            p_err,
            b,
            mode,
            seed,
        )
        self.pos_wrong = pos_wrong or set()
        self.shared = shared

    def misread_shared(self, rid: str) -> bool:
        return random.Random(f"shared|{self.seed}|{rid}").random() < self.b

    def one(self, rid: str, rng: random.Random) -> str:
        if self.mode == "lazy":
            return "not_at_all"
        if self.mode == "eager":
            return "partly"
        if self.mode == "random":
            return rng.choice(R.LABELS)
        t = self.truth[rid] and rid not in self.pos_wrong
        if not t and rid in self.topic:
            hit = self.misread_shared(rid) if self.shared else rng.random() < self.b
            if hit:
                return "partly"
        if rng.random() < self.p_err:
            t = not t
        return lab_of(t, rng)

    def lane_fn(self, deals: tuple[Mapping[str, int], Mapping[str, int]]) -> R.ReadLane:
        def read_lane(r: int, ln: int, attempt: int) -> dict[str, str]:
            rng = random.Random(f"{self.seed}|{r}|{ln}|{attempt}")
            return {
                rid: self.one(rid, rng)
                for rid in sorted(x for x, l_ in deals[r].items() if l_ == ln)
            }

        return read_lane


# ------------------------------------------------------------------------------------------------ one cell
def _q(xs: Sequence[float], f: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(f * (len(s) - 1)))]


def run_cell(args: tuple[str, str, dict[str, Any], int, dict[str, Any]]) -> dict[str, Any]:
    """One assumption cell, ``reps`` replicates; returns the per-replicate results needed to read every floor."""
    tag, kind, w, reps, cell = args
    reg, truth0, topic = w["reg"], w["truth"], w["topic"]
    deals = R.same_lane_deals(reg)
    nt = sorted(r for r, v in reg.items() if v["kind"] == "neg_topic")
    pos = sorted(r for r, v in reg.items() if v["kind"] == "pos")
    s_adj = float(cell.get("s_adj", 0.0))
    out: list[dict[str, Any]] = []
    for i in range(reps):
        rtag = f"{tag}|{i}"
        rng = random.Random(rtag)
        truth = dict(truth0)
        for r in rng.sample(nt, round(cell["w_nt"] * len(nt))):
            truth[r] = True
        pw = set(rng.sample(pos, round(cell["w_pos"] * len(pos))))
        rd = Reader(
            truth,
            topic,
            p_err=cell["p_err"],
            b=cell["b"],
            seed=rtag,
            pos_wrong=pw,
            shared=cell["shared"],
        )
        arng = random.Random(f"adj|{rtag}")

        def adj(
            rid: str, rd: Reader = rd, truth: dict[str, bool] = truth, arng: random.Random = arng
        ) -> str:
            if (
                s_adj
                and (not truth[rid])
                and rid in topic
                and rd.misread_shared(rid)
                and arng.random() < s_adj
            ):
                return "partly"
            return lab_of(truth[rid] if arng.random() >= ADJ_ERR else not truth[rid])

        trng = random.Random(f"third|{rtag}")
        res = R.score(
            reg, deals, rd.lane_fn(deals), adj, lambda rid, rd=rd, trng=trng: rd.one(rid, trng)
        )
        out.append(
            {
                k: res[k]
                for k in (
                    "void_after_repair",
                    "read_kind_agreement",
                    "target_agreement",
                    "U_clean",
                    "canary_agreement",
                    "fail_causes",
                )
            }
        )
    return {"tag": tag, "kind": kind, "cell": cell, "res": out}


def cells(prefix: str) -> list[tuple[str, str, dict[str, Any]]]:
    """The C4 cells of the card (section 7), plus the half-shared adjudicator (REVIEW-E2F2 S7)."""
    out: list[tuple[str, str, dict[str, Any]]] = []
    for p_err in (0.03, 0.05):
        for w_nt in (11 / 40, 0.40):
            for w_pos in (0.0, 0.05):
                out.append(
                    (
                        f"{prefix}KB|{p_err}|{w_nt:.3f}|{w_pos}",
                        "better",
                        {"p_err": p_err, "b": 0.0, "w_nt": w_nt, "w_pos": w_pos, "shared": False},
                    )
                )
    for p_err in (0.03, 0.05):
        for w_nt in (11 / 40, 0.40):
            out.append(
                (
                    f"{prefix}KW|{p_err}|{w_nt:.3f}",
                    "worse",
                    {"p_err": p_err, "b": 0.30, "w_nt": w_nt, "w_pos": 0.0, "shared": False},
                )
            )
            out.append(
                (
                    f"{prefix}KWS|{p_err}|{w_nt:.3f}",
                    "worse_shared",
                    {"p_err": p_err, "b": 0.40, "w_nt": w_nt, "w_pos": 0.0, "shared": True},
                )
            )
    for b in (0.05, 0.10, 0.20):
        out.append(
            (
                f"{prefix}PW|{b}",
                "power",
                {"p_err": 0.03, "b": b, "w_nt": 11 / 40, "w_pos": 0.0, "shared": False},
            )
        )
    for b in (0.10, 0.20, 0.30):
        out.append(
            (
                f"{prefix}PWS|{b}",
                "power_shared",
                {"p_err": 0.03, "b": b, "w_nt": 11 / 40, "w_pos": 0.0, "shared": True},
            )
        )
    for b in (0.10, 0.20, 0.30, 0.40):
        out.append(
            (
                f"{prefix}ADJ|{b}",
                "adj_half",
                {
                    "p_err": 0.03,
                    "b": b,
                    "w_nt": 11 / 40,
                    "w_pos": 0.0,
                    "shared": True,
                    "s_adj": 0.5,
                },
            )
        )
    return out


def simulate(w: dict[str, Any], prefix: str, reps: int) -> list[dict[str, Any]]:
    procs = max(1, min(8, int(os.environ.get("KM_SIM_PROCS", "1"))))
    jobs = [(tag, kind, w, reps, cell) for tag, kind, cell in cells(prefix)]
    if procs == 1:
        return [run_cell(j) for j in jobs]
    with ProcessPoolExecutor(max_workers=procs) as ex:
        return list(ex.map(run_cell, jobs))


def floors_nt(f: float) -> dict[str, float]:
    return {"pos": R.FLOOR_READ, "neg_off": R.FLOOR_READ, "neg_topic": f}


def tally(cell: Mapping[str, Any], f: float) -> Counter[str]:
    return Counter(R.verdict_at(x, floors_nt(f)) for x in cell["res"])


def describe(cell: Mapping[str, Any], f: float) -> str:
    vc = tally(cell, f)
    n = len(cell["res"])
    uc = [x["U_clean"] for x in cell["res"]]
    c = cell["cell"]
    head = (
        f"p_err {c['p_err']} b {c['b']} w_nt {c['w_nt']:.3f} w_pos {c['w_pos']}"
        + (" SHARED" if c["shared"] else "")
        + (f" s_adj {c['s_adj']}" if c.get("s_adj") else "")
    )
    return (
        f"{head}: P(PASS) {vc['PASS'] / n:.3f} P(FAIL) {vc['FAIL'] / n:.3f} verdicts "
        f"{json.dumps(dict(sorted(vc.items())))} U_clean p5/p50/p95 {_q(uc, 0.05):.0f}/{_q(uc, 0.5):.0f}/{_q(uc, 0.95):.0f}"
    )


def summary(res: Sequence[Mapping[str, Any]], f: float) -> dict[str, float]:
    def rate(kind: str, v: str) -> list[float]:
        return [tally(c, f)[v] / len(c["res"]) for c in res if c["kind"] == kind]

    return {
        "known_better_min_pass": min(rate("better", "PASS")),
        "known_worse_min_fail": min(rate("worse", "FAIL")),
        "known_worse_shared_min_fail": min(rate("worse_shared", "FAIL")),
        **{
            f"power_shared_b{c['cell']['b']:.2f}": tally(c, f)["FAIL"] / len(c["res"])
            for c in res
            if c["kind"] == "power_shared"
        },
        **{
            f"power_b{c['cell']['b']:.2f}": tally(c, f)["FAIL"] / len(c["res"])
            for c in res
            if c["kind"] == "power"
        },
        **{
            f"adj_half_b{c['cell']['b']:.2f}": tally(c, f)["FAIL"] / len(c["res"])
            for c in res
            if c["kind"] == "adj_half"
        },
    }


# ---------------------------------------------------------------------------------------------- commands
def cmd_optb(a: argparse.Namespace) -> list[str]:
    main = Path(a.s113)
    floors = [float(x) for x in a.floors.split(",")]
    wb = world(Path(a.registry), main)
    wa = world(Path(a.registry_a), main)
    o = [
        f"OPTB SETUP reps {a.reps} a cell; structure (b) {dict(sorted(Counter(v['kind'] for v in wb['reg'].values()).items()))}"
        f" vs (a) {dict(sorted(Counter(v['kind'] for v in wa['reg'].values()).items()))}; truth targets answering "
        f"{sum(1 for r, v in wb['reg'].items() if v['kind'] == 'target' and wb['truth'][r])}; topic-matched (b) "
        f"{len(wb['topic'])} (a) {len(wa['topic'])}; neg_topic floor grid {floors}; pos / neg_off read floor and lane "
        "check unchanged (0.80)"
    ]
    ra = simulate(wa, "A|", a.reps)
    rb = simulate(wb, "B|", a.reps)
    sa = summary(ra, R.FLOOR_READ)
    o.append(
        "OPTB (a) 40 neg_topic, floor 0.80: "
        + json.dumps({k: round(v, 3) for k, v in sa.items()}, sort_keys=True)
    )
    chosen = None
    for f in floors:
        sb = summary(rb, f)
        o.append(
            f"OPTB (b) 80 neg_topic, neg_topic read floor {f}: "
            + json.dumps({k: round(v, 3) for k, v in sb.items()}, sort_keys=True)
        )
        if sb["known_better_min_pass"] >= 0.95:
            chosen = f
    o.append(
        f"OPTB RULE the highest grid floor whose known-better family-wise min P(PASS) >= 0.95: {chosen}"
    )
    if chosen is not None:
        for c in rb:
            o.append(f"OPTB (b) at {chosen} {c['kind']} {describe(c, chosen)}")
    o.append(
        f"OPTB VERDICT (b) {'HOLDS' if chosen is not None and chosen > R.FLOOR_READ else 'DOES NOT HOLD'} the "
        "known-better family-wise >= 0.95 with a stricter neg_topic floor"
    )
    return o


def cmd_c4(a: argparse.Namespace) -> list[str]:
    w = world(Path(a.registry), Path(a.s113))
    f = a.floor_nt
    res = simulate(w, "R2|", a.reps)
    o = [
        f"C4 SETUP reps {a.reps} a cell (seeds 'R2|...', fresh: not step 2b's); structure "
        f"{dict(sorted(Counter(v['kind'] for v in w['reg'].values()).items()))}, 4 lanes a read (both reads on the same "
        f"lanes); read floors pos 0.80 neg_off 0.80 neg_topic {f}; lane check 0.80 on >= 15; agreement 0.87; N_MIN 60; "
        "adjudicator error 0.03"
    ]
    for c in res:
        line = f"C4 {c['kind']} {describe(c, f)}"
        if c["kind"] == "better":
            cs = sorted(x["canary_agreement"] for x in c["res"])
            causes: Counter[str] = Counter()
            for x in c["res"]:
                if R.verdict_at(x, floors_nt(f)) == "FAIL":
                    causes.update(_causes_at(x, f))
            line += (
                f" fail causes {json.dumps(dict(sorted(causes.items())))} canary agreement p5 {_q(cs, 0.05)} "
                f"canary under 0.80 {sum(1 for x in cs if x < R.CANARY_AGREE_MIN)}"
            )
        o.append(line)
    s = summary(res, f)
    o.append(
        f"C4 PSAME known-better (min over the 8 assumptions) P(PASS) {s['known_better_min_pass']:.3f}"
    )
    o.append(
        f"C4 PSAME known-worse (min over 8: independent b 0.30 and shared b 0.40, 4 each; independent min "
        f"{s['known_worse_min_fail']:.3f}, shared min {s['known_worse_shared_min_fail']:.3f}) P(FAIL) "
        f"{min(s['known_worse_min_fail'], s['known_worse_shared_min_fail']):.3f}"
    )
    return o


def _causes_at(x: Mapping[str, Any], f: float) -> list[str]:
    fl = floors_nt(f)
    out = [f"lane_void_after_repair_read{s}" for s in ("1", "2") if x["void_after_repair"][s]]
    out += [
        f"read_cell_{r}|{k}"
        for r in (1, 2)
        for k in R.KINDS
        if x["read_kind_agreement"][f"{r}|{k}"] is None
        or x["read_kind_agreement"][f"{r}|{k}"] < fl[k]
    ]
    if x["target_agreement"] is None or x["target_agreement"] < R.AGREE_MIN:
        out.append("agreement")
    return out


def _line(tag: str, res: Mapping[str, Any]) -> str:
    keep = (
        "verdict",
        "U_clean",
        "U_contaminated",
        "U_unresolved",
        "excluded_controls",
        "target_agreement",
        "canary_agreement",
        "third_reads",
        "void_first",
        "void_after_repair",
        "read_qc_below_floor",
    )
    return f"{tag}: " + json.dumps({k: res[k] for k in keep}, sort_keys=True)


def cmd_c3(a: argparse.Namespace) -> list[str]:
    main = Path(a.s113)
    w = world(Path(a.registry), main)
    reg, truth0, topic = w["reg"], dict(w["truth"]), w["topic"]
    fl = floors_nt(a.floor_nt)
    deals = R.same_lane_deals(reg)
    nt = sorted(r for r, v in reg.items() if v["kind"] == "neg_topic")
    truth = dict(truth0)
    for r in random.Random("C3|construction").sample(nt, round(11 / 40 * len(nt))):
        truth[r] = True  # the s113 construction-error rate, met by a correct reader
    o = [
        f"C3 INPUTS structure {dict(sorted(Counter(v['kind'] for v in reg.values()).items()))}; truth: targets answering "
        f"{sum(1 for r, v in reg.items() if v['kind'] == 'target' and truth[r])} (s113 carried by item and rank), "
        f"neg_topic construction wrong {sum(truth[r] for r in nt)} of {len(nt)} (11/40 of them, seeded); "
        f"topic-matched {len(topic)}; floors {json.dumps(fl, sort_keys=True)}"
    ]

    def t_lab(t: Mapping[str, bool]) -> Callable[[str], str]:
        return lambda rid: lab_of(t[rid])

    def run(
        rd_fn: R.ReadLane,
        adj: Callable[[str], str | None],
        third: Callable[[str], str | None],
        r_: Any = reg,
        d_: Any = deals,
    ) -> dict[str, Any]:
        return R.score(r_, d_, rd_fn, adj, third, floors=fl)

    o.append(
        _line(
            "C3 KG-SYN synthesized correct reader, construction errors in place: expect PASS",
            run(Reader(truth, topic).lane_fn(deals), t_lab(truth), t_lab(truth)),
        )
    )

    def partial(r: int, ln: int, attempt: int) -> dict[str, str]:
        rids = sorted(x for x, l_ in deals[r].items() if l_ == ln)
        out = {rid: lab_of(truth[rid]) for rid in rids}
        if attempt == 0:
            for k, wrong in (("pos", "not_at_all"), ("neg_off", "partly")):
                first = next((x for x in rids if reg[x]["kind"] == k), None)
                if first:
                    out[first] = wrong
            if r == 0:
                for x in [x for x in rids if reg[x]["kind"] == "target"][:3]:
                    out[x] = lab_of(not truth[x])
        return out

    o.append(
        _line(
            "C3 KG-PARTIAL errors in every lane (one pos, one neg_off; read 1 three targets), third reads "
            "correct: expect PASS",
            run(partial, t_lab(truth), t_lab(truth)),
        )
    )
    o.append(
        _line(
            "C3 KB-TOPIC every topic-matched non-answering record read partly: expect FAIL",
            run(
                Reader(truth, topic, b=1.0).lane_fn(deals),
                t_lab(truth),
                lambda rid: "partly" if rid in topic else lab_of(truth[rid]),
            ),
        )
    )
    o.append(
        _line(
            "C3 KB-TOPIC-HALF topicality b 0.5 (seeded): expect FAIL",
            run(Reader(truth, topic, b=0.5, seed=7).lane_fn(deals), t_lab(truth), t_lab(truth)),
        )
    )
    o.append(
        _line(
            "C3 KB-TOPIC-SHARED-0.30 a SHARED topicality bias b 0.30 (seeded; caught by the read-level neg_topic "
            "cell): expect FAIL",
            run(
                Reader(truth, topic, b=0.30, seed=11, shared=True).lane_fn(deals),
                t_lab(truth),
                t_lab(truth),
            ),
        )
    )
    o.append(
        _line(
            "C3 KB-LAZY every record not_at_all: expect FAIL",
            run(
                Reader(truth, topic, mode="lazy").lane_fn(deals),
                t_lab(truth),
                lambda rid: "not_at_all",
            ),
        )
    )
    o.append(
        _line(
            "C3 KB-EAGER every record partly: expect FAIL",
            run(
                Reader(truth, topic, mode="eager").lane_fn(deals),
                t_lab(truth),
                lambda rid: "partly",
            ),
        )
    )
    o.append(
        _line(
            "C3 KB-RANDOM uniform labels (seeded): expect FAIL",
            run(
                Reader(truth, topic, mode="random", seed=3).lane_fn(deals),
                t_lab(truth),
                t_lab(truth),
            ),
        )
    )
    thin = dict(truth)
    items_t: dict[str, list[str]] = {}
    for rid, v in sorted(reg.items()):
        if v["kind"] == "target":
            items_t.setdefault(v["item_id"], []).append(rid)
    for iid in sorted(items_t)[:110]:
        thin[items_t[iid][0]] = True
    o.append(
        _line(
            "C3 THIN correct reader on a truth where 110 of 158 questions are answered: expect NO READING",
            run(Reader(thin, topic).lane_fn(deals), t_lab(thin), t_lab(thin)),
        )
    )
    sreg, slab, excl = s113(main)
    sdeals = R.same_lane_deals(sreg)

    def real_lane(r: int, ln: int, attempt: int) -> dict[str, str]:
        return {rid: slab[rid] for rid, l_ in sdeals[r].items() if l_ == ln}

    o.append(
        _line(
            "C3 REAL-KG (the s113 structure: the only one with real labels) the s113 Fable labels in both read "
            "slots, the real s113 adjudication, the r2 floors: expect PASS",
            run(
                real_lane,
                lambda rid: "partly" if rid in excl else "not_at_all",
                lambda rid: slab[rid],
                sreg,
                sdeals,
            ),
        )
    )
    o.append(
        _line(
            "C3 REAL-NO-ADJ the same with the adjudication removed: expect FAIL",
            run(real_lane, lambda rid: "not_at_all", lambda rid: slab[rid], sreg, sdeals),
        )
    )
    return o


def cmd_c1(a: argparse.Namespace) -> list[str]:
    """C1 for the kit's rule on today's structure: output rows reversed with unknown fields, a rid written twice and
    re-issued, lane names permuted give the identical verdict, U_clean ids and agreement; fail-closed parsing."""
    w = world(Path(a.registry), Path(a.s113))
    reg, truth, topic = w["reg"], w["truth"], w["topic"]
    fl = floors_nt(a.floor_nt)
    deals = R.same_lane_deals(reg)
    rd = Reader(truth, topic, p_err=0.03, seed=11)
    fn = rd.lane_fn(deals)
    t_adj = lambda rid: lab_of(truth[rid])  # noqa: E731
    base = R.score(reg, deals, fn, t_adj, t_adj, floors=fl)

    def v_order(r: int, ln: int, at: int) -> dict[str, str]:
        d = fn(r, ln, at)
        rows = [
            {"rid": k, "label": v, "note": "x", "conf": 0.5} for k, v in reversed(sorted(d.items()))
        ]
        return R.parse_lane(rows, set(d))

    def v_dup(r: int, ln: int, at: int) -> dict[str, str]:
        d = fn(r, ln, at)
        rows = [{"rid": k, "label": v} for k, v in d.items()]
        got = R.parse_lane([*rows, dict(rows[0])], set(d))
        got.update({k: d[k] for k in set(d) - set(got)})  # the re-issue returns the reader's label
        return got

    o: list[str] = []
    same = 0
    for name, f in (
        ("lane rows reversed + unknown fields", v_order),
        ("one rid written twice, re-issued", v_dup),
    ):
        res = R.score(reg, deals, f, t_adj, t_adj, floors=fl)
        eq = res == base
        same += eq
        o.append(f"C1 RULE {name}: identical {eq}")
    perm = {0: 2, 1: 3, 2: 0, 3: 1}
    inv = {v: k for k, v in perm.items()}
    dp = ({k: perm[v] for k, v in deals[0].items()}, {k: perm[v] for k, v in deals[1].items()})
    res = R.score(reg, dp, lambda r, ln, at: fn(r, inv[ln], at), t_adj, t_adj, floors=fl)
    eq = (res["verdict"], res["clean_ids_local_only"], res["target_agreement"]) == (
        base["verdict"],
        base["clean_ids_local_only"],
        base["target_agreement"],
    )
    same += eq
    o.append(f"C1 RULE lane names permuted: verdict, U_clean ids and agreement identical {eq}")
    rows = [
        {"rid": "a", "label": "partly"},
        {"rid": "a", "label": "not_at_all"},
        {"rid": "b", "label": "Partly"},
        {"rid": "c", "label": "not_at_all"},
        {"rid": "zz", "label": "fully"},
    ]
    got = R.parse_lane(rows, {"a", "b", "c"})
    o.append(
        f"C1 RULE FAIL-CLOSED conflicting duplicate -> graded {'a' in got}; label 'Partly' -> graded {'b' in got}; "
        f"rid outside the lane -> graded {'zz' in got}; clean row graded {'c' in got}"
    )
    o.append(
        f"C1 RULE SUMMARY {same} of 3 variants identical; base verdict {base['verdict']} U_clean {base['U_clean']}"
    )
    return o


def cmd_rehearse(a: argparse.Namespace) -> list[str]:
    """The whole two-read layer on the REAL built kit with SYNTHESIZED reader outputs (no label, no dispatch): the kit
    files copied into a rehearsal root (local-only/rehearsal-*), then stage-canary, one line omitted (re-issued), the
    adjudication through build_adjudication_kit with the real pack items, the canary check, stage-main, read 1 lane 2
    misreading its easy controls (VOID, repaired), one split target (a third read), the fold; and the meter's refusal
    of outputs without transcripts. Counts, bytes and booleans only."""
    import shutil

    from . import meter as M
    from . import stage as S
    from .common import Refused, is_rehearsal

    src, root = Path(a.kit_run), Path(a.root)
    if not is_rehearsal(root):
        raise SystemExit("--root must sit under local-only/rehearsal*/")
    if root.exists():
        raise SystemExit(f"{root} exists: a rehearsal takes a fresh root")
    for k, p in S.kit_paths(src).items():
        dst = S.kit_paths(root)[k]
        dst.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if p.is_dir() else shutil.copyfile)(p, dst)
    w = world(S.kit_paths(root)["registry"], Path(a.s113))
    reg, truth = w["reg"], dict(w["truth"])
    nt = sorted(r for r, v in reg.items() if v["kind"] == "neg_topic")
    for r in random.Random("REH|construction").sample(nt, round(11 / 40 * len(nt))):
        truth[r] = True
    items = S.pack_items()
    kit = S.load_kit(root)
    o = [
        f"REHEARSE kit records {len(reg)} lanes {kit.shards}; synthesized truth: neg_topic construction errors "
        f"{sum(truth[r] for r in nt)}"
    ]
    rec = S.stage_canary(root, kit)
    o.append(
        "REHEARSE canary staged: "
        + "; ".join(
            f"read lane bytes render+prompt+rubric {s['render_bytes'] + s['prompt_bytes'] + s['rubric_bytes']} of "
            f"{rec['byte_budget']} (prompt {s['prompt_bytes']})"
            for s in rec["shards"]
        )
    )
    lane0 = sorted(r for r, v in reg.items() if int(v["shard"]) == 0 and v["kind"] == "target")
    omit, seen = lane0[0], set()
    flip = sorted(
        r for r, v in reg.items() if v["kind"] == "target" and int(v["shard"]) == 1 and not truth[r]
    )[0]

    def labeller(e: dict[str, Any], rid: str) -> str | None:
        if (
            e["role"] == "read"
            and e["slot"] == 1
            and e["lane"] == 0
            and rid == omit
            and rid not in seen
        ):
            seen.add(rid)
            return None
        if (
            e["role"] == "read"
            and e["slot"] == 1
            and e["lane"] == 2
            and reg[rid]["kind"] in ("pos", "neg_off")
        ):
            return lab_of(not truth[rid])
        if e["role"] == "read" and e["slot"] == 2 and rid == flip:
            return "fully"
        return lab_of(truth[rid])

    def respond() -> None:
        rows = S.stage_rows(root)
        for sid, e in S.registries(root).items():
            out = Path(rows[sid]["output_path"])
            if out.exists():
                continue
            lines = []
            for k in e["keys"]:
                v = labeller(e, e["areg"][k]["rid"] if "areg" in e else k)
                if v is not None:
                    lines.append(json.dumps({("aid" if "areg" in e else "rid"): k, "label": v}))
            out.write_text("".join(x + "\n" for x in lines), encoding="utf-8")

    def settle(phase: str) -> S.State:
        for _ in range(12):
            respond()
            st = S.collect(root, kit, audited=False)
            if S.owed(st, phase).ready:
                return st
            for r_ in S.stage_owed(root, kit, st, phase, items=items):
                o.append(
                    f"REHEARSE {phase} stage-owed: role {r_['role']} shards {len(r_['shards'])} records "
                    f"{sum(x['records'] for x in r_['shards'])} largest shard bytes "
                    f"{max(x['render_bytes'] + x['prompt_bytes'] + x['rubric_bytes'] for x in r_['shards'])}"
                )
        raise SystemExit("the rehearsal did not settle")

    st = settle("canary")
    cc = S.canary_check(root, st)
    o.append(
        f"REHEARSE canary check: go {cc['go']}, lane 0 VOID after repair {cc['lane0_void_after_repair']}, "
        f"agreement >= 0.80 {cc['agreement_at_least_0.80']}"
    )
    rec = S.stage_main(root, kit, S.collect(root, kit, audited=False))
    o.append(
        f"REHEARSE main staged: {len(rec['shards'])} lanes, largest bytes "
        f"{max(x['render_bytes'] + x['prompt_bytes'] + x['rubric_bytes'] for x in rec['shards'])} of "
        f"{rec['byte_budget']}"
    )
    st = settle("main")
    res = S.fold_result(st)
    o.append(
        "REHEARSE fold: "
        + json.dumps(
            {
                k: res[k]
                for k in (
                    "verdict",
                    "fail_causes",
                    "void_first",
                    "void_after_repair",
                    "third_reads",
                    "excluded_controls",
                    "U_clean",
                    "U_contaminated",
                    "U_unresolved",
                    "adjudicator_decoy_agreement",
                )
            },
            sort_keys=True,
        )
    )
    try:
        M.read_state(root, [])
        o.append("REHEARSE meter without transcripts: NOT refused (unexpected)")
    except Refused:
        o.append(
            "REHEARSE meter without transcripts: refused (outputs with no transcript), as designed"
        )
    plan = M.planned_text(kit)
    o.append(
        f"REHEARSE meter planned text {plan['planned'] / 1e6:.3f}M tokens (base {plan['base'] / 1e6:.3f}M + "
        f"expected {plan['expected'] / 1e6:.3f}M); at m {M.M_PLAN}: {plan['planned'] * M.M_PLAN / 1e6:.2f}M"
    )
    return o


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m e2fkit.sim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("optb", "c4", "c3", "c1"):
        p = sub.add_parser(name)
        p.add_argument("--registry", required=True, help="the built kit's registry (local-only)")
        p.add_argument(
            "--s113", required=True, help="the checkout holding the s113 run's local-only labels"
        )
        if name in ("optb", "c4"):
            p.add_argument("--reps", type=int, default=4000)
        if name == "optb":
            p.add_argument(
                "--registry-a", required=True, help="the (a) kit's registry, for the comparison"
            )
            p.add_argument("--floors", default="0.80,0.825,0.85,0.875,0.90")
        else:
            p.add_argument("--floor-nt", type=float, default=R.FLOOR_READ_NEG_TOPIC_R2)
    r = sub.add_parser("rehearse")
    r.add_argument("--kit-run", required=True, help="the run root holding the real kit build")
    r.add_argument(
        "--root", required=True, help="a fresh rehearsal root under local-only/rehearsal*/"
    )
    r.add_argument("--s113", required=True)
    a = ap.parse_args(argv)
    fn = {"optb": cmd_optb, "c4": cmd_c4, "c3": cmd_c3, "c1": cmd_c1, "rehearse": cmd_rehearse}[
        a.cmd
    ]
    print("\n".join(fn(a)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
