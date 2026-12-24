"""The ASSEMBLER: authored records + the Fable audit's keep / fix / drop -> the pack (DRIVER schema) + a counts-only
manifest (plan §5 CARDS+PACK row 2: "Freezing it fixes the pack composition by turn kind, which the cost formula needs").

Order of operations per seed (draw order):

1. the author record is validated (:func:`validate.validate_authored`); a refusal or an invalid record leaves the seed;
2. the audit decision applies: ``keep`` -> the author record; ``fix`` -> the ``fixed`` record, RE-validated (a fix that
   fails validation is a drop, class ``fix_invalid``); ``drop`` -> out, with its reason class; no decision -> out
   (``unaudited``: nothing enters the pack unaudited);
3. the record becomes a pack item (:func:`validate.to_item`) and is re-checked at item level against the chunk texts;
4. per evidence language ``quota`` surviving items enter the pack by :data:`SELECTION_RULE` (the P1 floor
   :data:`P1_MIN` as a hard constraint, review r3 R3-1: Card A C2 holds every P1 cell at >= 8 items; within it the
   least-filled template first, review r1 F9: refusals are not uniform across templates, so plain draw order could leave
   a follow-up type short; then the conversation-language class furthest below its draw share, review r2 N7; draw order
   last); the rest are reserve. A non-English language whose survivors cannot hold the floor is counted in the manifest
   outcome as ``p1_short_<lang>`` (the card's top-up draw is owed);
5. the pack's follow-up type counts are compared with the PLANNED composition of the quota (:func:`planned_type_need`,
   the counts Card A C2 COUNTS and its Wilson bars rest on): a type below its need is counted as
   ``type_short_<type>`` (review r4 R4-1: the P1 floor can double a template and move a type off its need). Before
   that count, per language, a type short is first closed from the reserve by the REPAIR pass of
   :func:`select_balanced` (review r5 R5-1): the fewest reserve swaps that hold the P1 floor and leave no type below
   the language's planned need, searched exhaustively by swap size within :data:`REPAIR_BUDGET`; only where no such
   swap exists is the type short counted, and a top-up draw is owed (Card A C2 COUNTS states the over-draw + filter
   procedure).

Each item has a SIDECAR meta record (:func:`validate.item_meta`: evidence language, priority class, template, every
superseded id) — the driver schema has no key for them, so they never ride in the item.

The pack file is TEXT-BEARING (user texts, excerpts) and is written under ``local-only/`` only; the manifest carries
counts and the pack's sha256, nothing else.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Any

from convask.pack.draw import EVIDENCE_LANGUAGES, P1_SHARE, TEMPLATES, SeedSet
from convask.pack.schema import kind_composition
from convask.pack.validate import item_meta, to_item, validate_authored, validate_item
from km.common.jsonl import jsonl_lines

AUDIT_DECISIONS = frozenset({"keep", "fix", "drop"})
#: Card A C2: every P1 cell ("en-><non-English evidence language>") holds at least this many pack items (review r2 N7,
#: r3 R3-1: a HARD floor of the selector, not a by-product of the class tie-break).
P1_MIN = 8
SELECTION_RULE = (
    "per evidence language: P1 floor first (once the remaining quota equals the P1 items still owed to reach "
    f"min({P1_MIN}, P1 available), only P1 items are eligible), then least-filled template, then the "
    "conversation-language class furthest below its draw share (P1 2/3 of non-English sets), draw order as tie-break; "
    "then the REPAIR pass: where a follow-up type is below the language's planned need, the fewest reserve swaps that "
    "hold the P1 floor and close every type (first found in draw order), else the greedy pick stands"
)
#: Upper bound on the candidate selections the repair pass evaluates per language (review r5 R5-1). The real draw's
#: shape (16 survivors, quota 12) is C(12,d) * C(4,d) summed over d <= 4 = 1,819 selections, i.e. EXHAUSTIVE.
REPAIR_BUDGET = 200_000


def _pclass_weight(pcl: str) -> int:
    """The draw's share of each class, as a weight (P1 : native = P1_SHARE num : den - num; base alone in English)."""
    num, den = P1_SHARE
    return num if pcl == "P1" else (den - num if pcl in ("P2", "P3") else 1)


def _type_counts(
    cands: Sequence[tuple[dict[str, Any], dict[str, Any]]], idx: Sequence[int]
) -> Counter[str]:
    tc: Counter[str] = Counter()
    for k in idx:
        tc.update(TEMPLATES[int(cands[k][1]["template"])])
    return tc


def repair_types(
    cands: Sequence[tuple[dict[str, Any], dict[str, Any]]],
    chosen: Sequence[int],
    rest: Sequence[int],
    need: Mapping[str, int],
    floor: int,
    budget: int = REPAIR_BUDGET,
) -> tuple[list[int], list[int]] | None:
    """The REPAIR pass (review r5 R5-1): the selection with the FEWEST swaps (``d`` chosen out, ``d`` reserve in) that
    keeps P1 >= ``floor`` (the floor stays hard) and leaves :func:`type_shortfall` against ``need`` empty; the first
    such in draw order at the smallest ``d``. Swap sizes are searched in full, ``d = 1, 2, ...`` up to
    ``min(len(chosen), len(rest))``, while the evaluated selections stay within ``budget`` (exhaustive over every
    quota-sized subset of the survivors when the whole space fits). ``None`` when none is found."""
    spent = 0
    for d in range(1, min(len(chosen), len(rest)) + 1):
        for out in combinations(chosen, d):
            keep = [k for k in chosen if k not in out]
            for into in combinations(rest, d):
                spent += 1
                if spent > budget:
                    return None
                new = keep + list(into)
                if sum(1 for k in new if cands[k][1]["pclass"] == "P1") < floor:
                    continue
                if not type_shortfall(_type_counts(cands, new), need):
                    left = sorted([k for k in rest if k not in into] + list(out))
                    return new, left
    return None


def select_balanced(
    cands: Sequence[tuple[dict[str, Any], dict[str, Any]]],
    quota: int,
    p1_min: int = P1_MIN,
    need: Mapping[str, int] | None = None,
) -> tuple[list[int], list[int]]:
    """Indices (into ``cands``, draw order) of the selected and the reserve items under :data:`SELECTION_RULE`.

    The P1 floor is a hard constraint (review r3 R3-1): the template-first key alone takes every surviving template once
    and lets the singletons decide the P1 count (7 of 12 on the real zh draw). The floor is ``min(p1_min, P1 available,
    quota)``; while the remaining quota is no larger than the P1 items still owed, only P1 candidates are eligible, and
    the template balance continues inside that set. With ``need`` (the language's :func:`planned_type_need`), a greedy
    pick that leaves a follow-up type below it goes through :func:`repair_types` (review r5 R5-1); the repaired
    selection replaces it only when it closes every type with the floor held."""
    filled: Counter[int] = Counter()
    by_pcl: Counter[str] = Counter()
    left = list(range(len(cands)))
    chosen: list[int] = []
    floor = min(p1_min, quota, sum(1 for _, m in cands if m["pclass"] == "P1"))

    def key(i: int) -> tuple[int, float, int]:
        pcl = str(cands[i][1]["pclass"])
        return (filled[int(cands[i][1]["template"])], by_pcl[pcl] / _pclass_weight(pcl), i)

    while left and len(chosen) < quota:
        owed = floor - by_pcl["P1"]
        pool = left
        if owed > 0 and quota - len(chosen) <= owed:
            pool = [i for i in left if cands[i][1]["pclass"] == "P1"]
        k = min(pool, key=key)
        left.remove(k)
        chosen.append(k)
        filled[int(cands[k][1]["template"])] += 1
        by_pcl[str(cands[k][1]["pclass"])] += 1
    if need is not None and type_shortfall(_type_counts(cands, chosen), need):
        fixed = repair_types(cands, chosen, left, need, floor)
        if fixed is not None:
            return fixed
    return chosen, left


def planned_type_need(quota: Mapping[str, int]) -> dict[str, int]:
    """Follow-up turns per type the quota's PLANNED template multiset carries (rank ``r`` -> ``TEMPLATES[r % 12]`` per
    language, as :func:`convask.pack.draw.assign_templates` plans it): the per-type need of Card A C2 COUNTS (whole
    cycles: correction 6 and every other type 5 per cycle of twelve)."""
    need: Counter[str] = Counter()
    for q in quota.values():
        for r in range(q):
            need.update(TEMPLATES[r % len(TEMPLATES)])
    return dict(sorted(need.items()))


def type_shortfall(counts: Mapping[str, int], need: Mapping[str, int]) -> dict[str, int]:
    """type -> need - count for every follow-up type below its need (review r4 R4-1)."""
    return {t: n - counts.get(t, 0) for t, n in sorted(need.items()) if counts.get(t, 0) < n}


def read_jsonl(paths: Sequence[Path]) -> list[Any]:
    out: list[Any] = []
    for p in paths:
        for line in jsonl_lines(p.read_text(encoding="utf-8")):
            if line.strip():
                out.append(json.loads(line))
    return out


def by_unit(records: Sequence[Any]) -> tuple[dict[str, dict[str, Any]], int]:
    """unit_id -> record; a unit written twice keeps NEITHER (returned as the duplicate count)."""
    seen: dict[str, dict[str, Any]] = {}
    dup: set[str] = set()
    for r in records:
        if not isinstance(r, dict) or not isinstance(r.get("unit_id"), str):  # pyright: ignore[reportUnknownMemberType]
            continue
        rd: dict[str, Any] = r  # pyright: ignore[reportUnknownVariableType]
        uid: str = rd["unit_id"]
        if uid in seen:
            dup.add(uid)
        seen[uid] = rd
    for u in dup:
        del seen[u]
    return seen, len(dup)


@dataclass
class Assembly:
    items: list[dict[str, Any]] = field(default_factory=list)
    reserve: list[dict[str, Any]] = field(default_factory=list)
    #: item_id -> sidecar meta (pack and reserve items)
    meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    outcome: Counter[str] = field(default_factory=Counter)
    refusals: Counter[str] = field(default_factory=Counter)
    drops: Counter[str] = field(default_factory=Counter)
    fixes: Counter[str] = field(default_factory=Counter)
    problems: Counter[str] = field(default_factory=Counter)


def _problem_class(msg: str) -> str:
    """A coarse, text-free class of a validator message (for the counts-only manifest)."""
    for key in (
        "excerpt",
        "focus",
        "gold",
        "reshape",
        "correction",
        "fact_id",
        "facts, want",
        "user text",
        "plan",
        "keys",
    ):
        if key in msg:
            return key.replace(", want", "_count").replace(" ", "_")
    return "other"


def assemble(
    seeds: Sequence[SeedSet],
    authored: Sequence[Any],
    audits: Sequence[Any],
    quota: Mapping[str, int],
) -> Assembly:
    a = Assembly()
    auth, dup_a = by_unit(authored)
    aud, dup_d = by_unit(audits)
    a.outcome["duplicate_author_record"] = dup_a
    a.outcome["duplicate_audit_record"] = dup_d
    kept: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {
        lang: [] for lang in EVIDENCE_LANGUAGES
    }
    for s in seeds:
        rec = auth.get(s.seed_id)
        if rec is None:
            a.outcome["no_author_record"] += 1
            continue
        v = validate_authored(s, rec)
        if v.status == "refused":
            a.outcome["refused"] += 1
            a.refusals[v.refusal or "?"] += 1
            continue
        if v.status == "invalid":
            a.outcome["author_invalid"] += 1
            for msg in v.problems:
                a.problems[_problem_class(msg)] += 1
            continue
        d = aud.get(s.seed_id)
        if d is None or d.get("decision") not in AUDIT_DECISIONS:
            a.outcome["unaudited"] += 1
            continue
        if d["decision"] == "drop":
            a.outcome["dropped"] += 1
            a.drops[str(d.get("reason_class", "?"))] += 1
            continue
        final: Mapping[str, Any] = rec
        if d["decision"] == "fix":
            fixed = d.get("fixed")
            cand = {"unit_id": s.seed_id, **fixed} if isinstance(fixed, dict) else None
            fv = validate_authored(s, cand)
            if cand is None or fv.status != "authored":
                a.outcome["dropped"] += 1
                a.drops["fix_invalid"] += 1
                continue
            a.fixes[str(d.get("fix_class", "?"))] += 1
            final = cand
        item = to_item(s, final)
        texts = {c.chunk_id: c.text for c in s.chunks}
        if validate_item(item, texts):
            a.outcome["item_invalid"] += 1
            continue
        a.outcome["kept" if d["decision"] == "keep" else "fixed"] += 1
        kept.setdefault(s.evidence_language, []).append((item, item_meta(s, final)))
    for lang, cands in kept.items():
        q = quota.get(lang, 0)
        chosen, rest = select_balanced(cands, q, need=planned_type_need({lang: q}))
        a.items.extend(cands[k][0] for k in chosen)
        a.reserve.extend(cands[k][0] for k in rest)
        a.meta.update((it["item_id"], m) for it, m in cands)
        if len(cands) < q:
            a.outcome[f"short_{lang}"] = q - len(cands)
        p1 = sum(1 for k in chosen if cands[k][1]["pclass"] == "P1")
        if lang != "en" and p1 < min(P1_MIN, q):
            # C2's P1 floor cannot be held from the survivors: the card's top-up draw is owed (counts only)
            a.outcome[f"p1_short_{lang}"] = min(P1_MIN, q) - p1
    got = Counter(t["follow_up_type"] for i in a.items for t in i["turns"][1:])
    for t, short in type_shortfall(got, planned_type_need(quota)).items():
        # C2 COUNTS' per-type need is not met although the repair pass ran (no floor-holding reserve swap closes it):
        # a top-up draw is owed (Card A C2 COUNTS: over-draw + filter by (template, pclass))
        a.outcome[f"type_short_{t}"] = short
    return a


def _meta(a: Assembly, item: Mapping[str, Any], key: str) -> str:
    return str(a.meta.get(item["item_id"], {}).get(key, "?"))


def pack_bytes(items: Sequence[Mapping[str, Any]]) -> bytes:
    return "".join(json.dumps(i, ensure_ascii=False, sort_keys=True) + "\n" for i in items).encode(
        "utf-8"
    )


def manifest(a: Assembly, quota: Mapping[str, int]) -> dict[str, Any]:
    """COUNTS ONLY (+ the pack sha256): no item id, no text."""
    items = a.items
    types = Counter(t["follow_up_type"] for i in items for t in i["turns"])
    facts = Counter(str(len(t["checklist"])) for i in items for t in i["turns"])
    return {
        "pack_sha256": hashlib.sha256(pack_bytes(items)).hexdigest(),
        "items": len(items),
        "reserve": len(a.reserve),
        "quota": dict(quota),
        "selection_rule": SELECTION_RULE,
        "by_evidence_language": dict(
            sorted(Counter(_meta(a, i, "evidence_language") for i in items).items())
        ),
        "by_conversation_language": dict(sorted(Counter(i["language"] for i in items).items())),
        "by_pclass": dict(sorted(Counter(_meta(a, i, "pclass") for i in items).items())),
        "by_template": dict(sorted(Counter(_meta(a, i, "template") for i in items).items())),
        #: R-114-5/6 cells "<conversation language>-><evidence language>" (Card A C2: >= 8 items per P1 cell)
        "by_cell": dict(
            sorted(
                Counter(
                    f"{i['language']}->{_meta(a, i, 'evidence_language')}" for i in items
                ).items()
            )
        ),
        "turns": sum(len(i["turns"]) for i in items),
        "turns_per_item": dict(sorted(Counter(str(len(i["turns"])) for i in items).items())),
        "by_follow_up_type": dict(sorted(types.items())),
        "kind_composition": kind_composition(items),
        "facts_per_turn": dict(sorted(facts.items())),
        "facts_total": sum(len(t["checklist"]) for i in items for t in i["turns"]),
        "corrections": sum(len(i["consolidate"]["corrections"]) for i in items),
        "union_facts_total": sum(len(i["consolidate"]["checklist_union"]) for i in items),
        "named_focus_turns": sum(
            1 for i in items for t in i["turns"] if t["follow_up_type"] == "drilldown_named"
        ),
        "outcome": dict(sorted(a.outcome.items())),
        "refusals": dict(sorted(a.refusals.items())),
        "drops": dict(sorted(a.drops.items())),
        "fixes": dict(sorted(a.fixes.items())),
        "author_problem_classes": dict(sorted(a.problems.items())),
    }


def _local_only(path: Path) -> None:
    if "local-only" not in path.resolve().parts:
        raise ValueError(
            f"the pack is text-bearing: write it under a local-only/ directory, not {path}"
        )


def write_pack(path: Path, items: Sequence[Mapping[str, Any]]) -> str:
    """Write the pack JSONL under ``local-only/`` (refused elsewhere); returns its sha256."""
    _local_only(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = pack_bytes(items)
    path.write_bytes(body)
    return hashlib.sha256(body).hexdigest()


def meta_path(pack_path: Path) -> Path:
    return pack_path.with_name(pack_path.stem + ".meta.jsonl")


def write_meta(pack_path: Path, a: Assembly) -> Path:
    """The sidecar meta JSONL next to the pack (pack items first, in pack order, then reserve), under ``local-only/``."""
    path = meta_path(pack_path)
    _local_only(path)
    rows = [a.meta[i["item_id"]] for i in (*a.items, *a.reserve)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )
    return path
