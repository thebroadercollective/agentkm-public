"""THE RULE of the E2f two-read label round (CARD-E2F section 4; r2 adds the per-kind read floor of option (b),
owner R-146-48), as the kit runs it. The card's specification in code is PREP-E2F's tools/e2f_rule.py; this module is
the same rule, statement for statement, with ONE generalisation: the read check's floor is per control kind
(``floors``; r1 = 0.80 for every kind, r2 = 0.80 for pos / neg_off and FLOOR_READ_NEG_TOPIC_R2 for neg_topic).
tests/unit/eval_tools/test_e2fkit_rule.py shows it equal to the specification at the r1 floors.
cal_label_kit.fold_labels (per-lane and per-kind statistics) is imported unchanged, never re-spelled.

  registry   ONE kit build (cal_label_kit build): targets + pos + neg_off + neg_topic, 4 shards.
  deals      read 1 = the build's shards; read 2 = the SAME lanes (each lane's records in another seeded order), read
             by other readers; a lane = (read, shard).
  parse      a rid written twice in one lane, a rid outside the lane or a label outside LABELS -> no grade in that read;
             the record is re-issued ONCE to a fresh reader (the kit's stage step); still none -> no grade.
  exclusions every neg_topic control read fully / partly by EITHER read -> one blind adjudication read; adjudicated
             fully / partly -> excluded from BOTH reads.
  lane check per read, the lane's agreement over ALL its valid controls (kinds pooled) >= FLOOR_LANE on >=
             LANE_MIN_VALID valid controls, else VOID.
  repair     every VOID lane re-read ONCE, whole, by a fresh reader in the same slot; re-adjudicate; re-fold.
  read check per read and kind, the agreement over the read's valid controls >= floors[kind].
  settle     a target: both reads graded and agreeing (answers vs not_at_all) -> that; split -> a third fresh read;
             a read missing -> unresolved.
  agreement  the share of targets graded in both reads on which they agree (answers vs not_at_all).
  U_clean    every target of the item settled not_at_all; contaminated = any settled answers; else unresolved.
  VERDICT    FAIL: a lane VOID after its repair, a read-check cell under its floor, or agreement < AGREE_MIN;
             NO READING (thin): otherwise U_clean < N_MIN; PASS otherwise.
Counts only in every output, except ``clean_ids_local_only`` (item keys: written under local-only/ only).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

FLOOR_LANE = 0.80
LANE_MIN_VALID = 15
FLOOR_READ = 0.80
#: CARD-E2F r2 (option (b), owner R-146-48): the read-level neg_topic floor, chosen by the zero-cost simulation of
#: step 2b BEFORE any label exists (the highest grid floor keeping the known-better family-wise >= 0.95), confirmed by
#: C4 on the real deal (evidence/e2f2_optb.out, e2f2_c4.out).
FLOOR_READ_NEG_TOPIC_R2 = 0.85
MIN_VALID = 5  # fold_labels' own per-cell count (reported by fold_labels, not a verdict input)
AGREE_MIN = 0.87
N_MIN = 60
CANARY_AGREE_MIN = 0.80
KINDS: tuple[str, ...] = ("pos", "neg_off", "neg_topic")
ANSWERS = frozenset({"fully", "partly"})
LABELS: tuple[str, ...] = ("fully", "partly", "not_at_all")
EXCLUDE_REASON = "adjudicated: the passage answers the question item (construction truth wrong)"

FLOORS_R1: dict[str, float] = dict.fromkeys(KINDS, FLOOR_READ)
FLOORS_R2: dict[str, float] = {
    "pos": FLOOR_READ,
    "neg_off": FLOOR_READ,
    "neg_topic": FLOOR_READ_NEG_TOPIC_R2,
}

ReadLane = Callable[[int, int, int], dict[str, str]]


def parse_lane(
    rows: Sequence[Mapping[str, Any]], lane_rids: set[str], key: str = "rid"
) -> dict[str, str]:
    """A lane's output rows -> {rid: label}. A rid written twice (even identically), outside the lane, or with a label
    outside LABELS (case included) gets no grade: never last-wins."""
    seen: Counter[str] = Counter(str(r.get(key)) for r in rows)
    got: dict[str, str] = {}
    for r in rows:
        rid, v = str(r.get(key)), r.get("label")
        if rid in lane_rids and seen[rid] == 1 and v in LABELS:
            got[rid] = str(v)
    return got


def same_lane_deals(
    registry: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, int], dict[str, int]]:
    """Read 2 reads read 1's lanes: both deals are the build's shard of each record (the order inside a lane is the
    stage step's; it does not enter the rule)."""
    d1 = {rid: int(v["shard"]) for rid, v in registry.items()}
    return d1, dict(d1)


def fold_read(
    registry: Mapping[str, Mapping[str, Any]],
    deal: Mapping[str, int],
    labels: Mapping[str, str],
    exclude: Mapping[str, str],
) -> dict[str, Any]:
    """cal_label_kit.fold_labels on one read's labels with the read's deal as the shard."""
    from cal_label_kit import fold_labels

    reg = {rid: {**v, "shard": deal[rid]} for rid, v in registry.items()}
    return fold_labels(
        reg,
        [{"rid": r, "label": v} for r, v in labels.items()],
        exclude=exclude,
        min_control_agreement=FLOOR_LANE,
        min_valid_controls=MIN_VALID,
    )


def lane_qc(f: Mapping[str, Any], shards: int) -> tuple[list[int], dict[str, float | None]]:
    """(void lanes, read-level agreement by kind) from one fold_labels result: the per-shard pooled rate and the
    per-(shard, kind) valid counts; fold_labels' own void / unreadable lists are NOT used."""
    rate = f["control_agreement_by_shard"]
    nval = f["valid_controls_by_shard_kind"]
    read_k: dict[str, float | None] = {k: f["control_agreement_by_kind"].get(k) for k in KINDS}
    void: list[int] = []
    for sh in range(shards):
        n = sum(nval.get(f"{sh}|{k}", 0) for k in KINDS)
        if n < LANE_MIN_VALID or rate.get(str(sh), 0.0) < FLOOR_LANE:
            void.append(sh)
    return void, read_k


def disputed(
    registry: Mapping[str, Mapping[str, Any]], labels: Sequence[Mapping[str, str]]
) -> list[str]:
    """Every neg_topic control read fully / partly by EITHER read (sorted rids)."""
    return sorted(
        rid
        for rid, v in registry.items()
        if v["kind"] == "neg_topic" and any(lab.get(rid) in ANSWERS for lab in labels)
    )


def score(
    registry: Mapping[str, Mapping[str, Any]],
    deals: tuple[Mapping[str, int], Mapping[str, int]],
    read_lane: ReadLane,
    adjudicate: Callable[[str], str | None],
    third: Callable[[str], str | None],
    *,
    shards: int = 4,
    floors: Mapping[str, float] = FLOORS_R1,
) -> dict[str, Any]:
    """read_lane(read, lane, attempt) -> {rid: label} for that lane's records (attempt 0 = the first read with its
    re-issues, 1 = the repair with its re-issues); adjudicate(rid) -> the adjudication label of a disputed neg_topic
    control (None = ungraded after its re-issue: not excluded, the construction truth stands); third(rid) -> the label
    of a third fresh read (None = none). Returns counts and the verdict."""
    if set(floors) != set(KINDS):
        raise ValueError(f"floors must name exactly {KINDS}")
    labels: list[dict[str, str]] = [{}, {}]
    for r in (0, 1):
        for ln in range(shards):
            labels[r].update(read_lane(r, ln, 0))
    exclude: dict[str, str] = {}

    def adjudicate_all() -> None:
        for rid in disputed(registry, labels):
            if rid not in exclude and adjudicate(rid) in ANSWERS:
                exclude[rid] = EXCLUDE_REASON

    adjudicate_all()
    folds = [fold_read(registry, deals[r], labels[r], exclude) for r in (0, 1)]
    voids = [lane_qc(folds[r], shards)[0] for r in (0, 1)]
    repaired = {0: list(voids[0]), 1: list(voids[1])}
    for r in (0, 1):
        for ln in voids[r]:
            for rid in [x for x, l_ in deals[r].items() if l_ == ln]:
                labels[r].pop(rid, None)
            labels[r].update(read_lane(r, ln, 1))
    if voids[0] or voids[1]:
        adjudicate_all()
        folds = [fold_read(registry, deals[r], labels[r], exclude) for r in (0, 1)]
    qc = [lane_qc(folds[r], shards) for r in (0, 1)]
    void_after = {r: qc[r][0] for r in (0, 1)}
    read_kind = {r: qc[r][1] for r in (0, 1)}
    read_below: list[str] = []
    for r in (0, 1):
        for k in KINDS:
            v = read_kind[r][k]
            if v is None or v < floors[k]:
                read_below.append(f"{r + 1}|{k}")
    read_below.sort()
    targets = sorted(rid for rid, v in registry.items() if v["kind"] == "target")
    both = [rid for rid in targets if rid in labels[0] and rid in labels[1]]
    agree_n = sum(1 for rid in both if (labels[0][rid] in ANSWERS) == (labels[1][rid] in ANSWERS))
    agreement = round(agree_n / len(both), 4) if both else None
    settled: dict[str, str | None] = {}
    n_third = 0
    for rid in targets:
        a, b = labels[0].get(rid), labels[1].get(rid)
        if a is None or b is None:
            settled[rid] = None
        elif (a in ANSWERS) == (b in ANSWERS):
            settled[rid] = a
        else:
            n_third += 1
            settled[rid] = third(rid)
    per_item: dict[str, list[str | None]] = defaultdict(list)
    for rid in targets:
        per_item[registry[rid]["item_id"]].append(settled[rid])
    clean = sorted(
        i for i, v in per_item.items() if all(x is not None and x not in ANSWERS for x in v)
    )
    contaminated = sorted(
        i for i, v in per_item.items() if any(x in ANSWERS for x in v if x is not None)
    )
    unresolved = sorted(set(per_item) - set(clean) - set(contaminated))
    causes = (
        [f"lane_void_after_repair_read{r + 1}" for r in (0, 1) if void_after[r]]
        + [f"read_cell_{c}" for c in read_below]
        + (["agreement"] if agreement is None or agreement < AGREE_MIN else [])
    )
    lane0 = [rid for rid in both if deals[0].get(rid) == 0 and deals[1].get(rid) == 0]
    canary_agreement = (
        round(
            sum(1 for rid in lane0 if (labels[0][rid] in ANSWERS) == (labels[1][rid] in ANSWERS))
            / len(lane0),
            4,
        )
        if lane0
        else None
    )
    verdict = "FAIL" if causes else ("NO READING" if len(clean) < N_MIN else "PASS")
    return {
        "verdict": verdict,
        "fail_causes": causes,
        "canary_agreement": canary_agreement,
        "void_first": {str(r + 1): repaired[r] for r in (0, 1)},
        "void_after_repair": {str(r + 1): void_after[r] for r in (0, 1)},
        "read_kind_agreement": {f"{r + 1}|{k}": read_kind[r][k] for r in (0, 1) for k in KINDS},
        "read_qc_below_floor": read_below,
        "floors": dict(floors),
        "excluded_controls": len(exclude),
        "target_agreement": agreement,
        "third_reads": n_third,
        "U_clean": len(clean),
        "U_contaminated": len(contaminated),
        "U_unresolved": len(unresolved),
        "clean_ids_local_only": clean,
    }


def verdict_at(res: Mapping[str, Any], floors: Mapping[str, float]) -> str:
    """The verdict ``score`` would give at other read floors, from one result: the floors enter only the read check
    (the repair, U_clean and the agreement do not depend on them), so this is exact. Used by the simulation."""
    void = any(res["void_after_repair"][s] for s in ("1", "2"))
    below = any(
        res["read_kind_agreement"][f"{r}|{k}"] is None
        or res["read_kind_agreement"][f"{r}|{k}"] < floors[k]
        for r in (1, 2)
        for k in KINDS
    )
    agr = res["target_agreement"]
    if void or below or agr is None or agr < AGREE_MIN:
        return "FAIL"
    return "NO READING" if res["U_clean"] < N_MIN else "PASS"
