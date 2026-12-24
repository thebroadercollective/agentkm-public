"""The kmeval adjudication pack builder (lane L3c; DESIGN §4.3, §5.3; plan Rev 2 §4 item 5, §5 W-A1/W-A2).

Four products, all text-bearing and therefore written under a ``local-only/`` directory only:

1. **en / ru items from the owner gold (human-gold).** The pool is the union of the three owner
   sittings (:data:`GOLD_SETS`); ``gold-2026-08-dev`` / ``-holdout`` are subsets of ``gold-2026-08``
   and are only checked to be. Pairs are deduped by ``pair_key`` (the durable content key), keeping
   the most recent verdict; an owner ``unsure`` is kept as ``gold='unsure'`` (the scorecard
   convention: it scores 0 whatever the verdict). 200 per language, seeded, apportioned
   proportionally over the cells signal x claim-bearing x gold x decision path.
2. **zh items.** Silver pairs from the bundle's Han queue draw, labelled by two blind Opus passes
   (W-A1) and a Fable adjudication of the disagreements (W-A2), plus the owner-judged Han pairs
   (``han/han_owner_pairs.jsonl``) as human-gold when the bundle carries them. :func:`select_zh`
   takes every owner pair the floors leave room for (LLM-decided >= 25 %, signal >= 25 %), then
   silver, steering the accept share toward the en/ru gold's.
3. **The W-A1 / W-A2 label kit**: blind renders (no score, no decision path, no stratum),
   byte-budgeted shards with known-label control units first (gradekit ``shard_budget``), one
   prompt file per shard, and :func:`finalize`.
4. **Frozen batches + packs**: 8 pairs per :class:`AdjudicationItem`, homogeneous in language,
   seeded order; a main pack (en/ru now, zh appended when labelled) and a separate canary pack.

Script class (DESIGN §4.3, r1-m16): ``zh`` if Han is in a canonical name or any alias; else ``ru``
if Cyrillic is; else ``mixed`` when Cyrillic appears only in a claim quote (excluded from ru, and
from en); else ``en``.

Determinism: every ordering is a sort by ``sha256(seed | ...)``; no ``random`` state, no
input-order dependence.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict

from kmeval.packs import AdjudicationItem, Deviation, Manifest, PairRec, sha256_bytes, write_pack
from packbuilder.export_clone import LLM_PATHS
from packbuilder.select import largest_remainder

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
GOLD_ROOT = REPO / "eval" / "gold" / "resolution" / "adjudication"
DEFAULT_OUT = Path("/home/user/source/agentkm/modeleval/packs/local-only/L3c")
PROMPTS = HERE / "prompts"
LABEL_PROMPT = PROMPTS / "adj_label_v1.md"
ADJUDICATE_PROMPT = PROMPTS / "adj_adjudicate_v1.md"
SHARD_BUDGET_PY = REPO / "eval" / "tools" / "gradekit" / "shard_budget.py"

#: newest sitting first (only for the census print; recency is decided per verdict by ``decided_at``).
GOLD_SETS: tuple[str, ...] = ("gold-2026-08-cert-attempt2", "gold-2026-08-cert", "gold-2026-08")
SUBSET_SETS: tuple[str, ...] = ("gold-2026-08-dev", "gold-2026-08-holdout")
#: one trust tier per canary file (both are authored canaries, never an owner sitting).
CANARY_FILES: dict[str, Literal["human-gold", "silver", "synthetic"]] = {
    "canaries.jsonl": "synthetic",
    "canaries-boundary-v2.jsonl": "synthetic",
}
CANARY_GOLD = {"same": "accept", "distinct": "reject"}
OWNER_VERDICTS = ("accept", "reject", "unsure")

SEED = "kmeval-s139-L3c-adjudication"
PER_LANGUAGE = 200
BATCH = 8
FLOOR_SHARE = 0.25
ZH_OVERDRAW = 300  # ~1.5x the 200 target, for labelling losses (plan §4 item 5)
CONTROLS_PER_SHARD = 4
#: per-shard bytes for the label waves: below gradekit BYTE_BUDGET (580k, the ceiling) so each labeller reads
#: ~100 units and every pass carries several known-label controls; never above the ceiling.
LABEL_BYTE_BUDGET = 200_000
CLAIMS_SHOWN = 4

LABELS = ("same", "different", "unsure")
LABEL_GOLD = {"same": "accept", "different": "reject"}
BASIS = (
    "name_variant",
    "translation_or_transliteration",
    "alias_or_identifier_match",
    "claims_corroborate",
    "homonym",
    "version_or_edition",
    "instance_or_subset",
    "part_or_component",
    "hypernym_or_hyponym",
    "different_type_or_role",
    "insufficient_evidence",
    "other",
)
NOTE_MAX = 400  # characters; the rubric asks for <= 25 words

# budget constants (DESIGN §5.3): ~660 output tokens per 8-pair call, 2 replicates; verifier re-asks ~20k /
# 600 pairs; Han singleton retries ~15k / 200 zh pairs.
TOKENS_PER_BATCH_CALL = 660
REPLICATES = 2
VERIFIER_TOKENS_PER_PAIR = 20_000 / 600
HAN_RETRY_TOKENS_PER_PAIR = 15_000 / 200

ScriptClass = Literal["en", "ru", "zh", "mixed"]
Gold = Literal["accept", "reject", "unsure"]
TrustT = Literal["human-gold", "silver", "synthetic"]


class BuildError(ValueError):
    pass


def _h(seed: str, *parts: object) -> str:
    return hashlib.sha256("|".join([seed, *map(str, parts)]).encode()).hexdigest()


def _jsonl(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            if "_header" not in d:
                out.append(d)
    return out


def _line(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def require_local_only(path: Path) -> Path:
    """Every product here carries corpus text: refuse any output path outside a ``local-only/`` directory."""
    p = Path(path).resolve()
    if "local-only" not in p.parts:
        raise BuildError(f"{p}: text-bearing output must live under a local-only/ directory")
    return p


# ------------------------------------------------------------ script / features

_RANGES: dict[str, tuple[tuple[int, int], ...]] | None = None


def _ranges() -> dict[str, tuple[tuple[int, int], ...]]:
    global _RANGES
    if _RANGES is None:
        from km.common.lang import SCRIPT_RANGES, Script

        _RANGES = {"han": SCRIPT_RANGES[Script.HAN], "cyrillic": SCRIPT_RANGES[Script.CYRILLIC]}
    return _RANGES


def has_script(text: str, script: Literal["han", "cyrillic"]) -> bool:
    rng = _ranges()[script]
    return any(lo <= ord(ch) <= hi for ch in text or "" for lo, hi in rng)


def _alias(a: Any) -> str:
    return str(a.get("alias") or "") if isinstance(a, dict) else str(a or "")


def side_names(side: Mapping[str, Any]) -> list[str]:
    return [str(side.get("canonical_name") or ""), *(_alias(a) for a in side.get("aliases") or ())]


def script_class(row: Mapping[str, Any]) -> ScriptClass:
    """DESIGN §4.3 / r1-m16: names + aliases decide zh / ru; quote-only Cyrillic is ``mixed``; else en."""
    names = [n for s in ("left", "right") for n in side_names(row[s])]
    if any(has_script(n, "han") for n in names):
        return "zh"
    if any(has_script(n, "cyrillic") for n in names):
        return "ru"
    quotes = [str(c.get("quote") or "") for s in ("left", "right") for c in row[s].get("claims") or ()]
    if any(has_script(q, "cyrillic") for q in quotes):
        return "mixed"
    return "en"


def is_signal(row: Mapping[str, Any]) -> bool:
    """Production's 1c classifier on the snapshot names (``signal_class.name_blanket_containment``)."""
    from km.claims.adjudication.signal_class import name_blanket_containment

    return name_blanket_containment(
        str(row["left"].get("canonical_name") or ""), str(row["right"].get("canonical_name") or "")
    )


def is_llm_decided(row: Mapping[str, Any]) -> bool:
    """L2-export's mapping (export_clone.LLM_PATHS): decision_path in {two_high_llm, llm_new,
    llm_accept_veto}."""
    return str(row.get("decision_path") or "") in LLM_PATHS


def path_of(row: Mapping[str, Any]) -> str:
    return str(row.get("decision_path") or row.get("source") or row.get("stratum") or "-")


#: How a Han-queue / owner-Han row is classed. ``names`` = DESIGN §4.3 literally (Han in a canonical name or
#: alias; a Han-queue row named in Latin is ``en``). ``pair_script`` = production's own Han fence
#: (``campaign.pair_script`` == HAN, journaled as ``row["pair_script"] == "han"``): the item language
#: decides, so every queue / owner row is ``zh``. Only rows journaled ``pair_script == "han"`` are affected.
ZhRule = Literal["names", "pair_script"]
ZH_RULES: tuple[str, ...] = ("names", "pair_script")
DEFAULT_ZH_RULE: ZhRule = "names"


def han_class(row: Mapping[str, Any], rule: ZhRule) -> ScriptClass:
    if rule == "pair_script" and str(row.get("pair_script") or "") == "han":
        return "zh"
    return script_class(row)


def make_pair(
    row: dict[str, Any], gold: Gold, trust: TrustT, *, script: ScriptClass | None = None
) -> PairRec:
    """The row is passed through verbatim (``packs_from_manifest`` shape); features are recomputed here."""
    return PairRec(
        item_id=str(row["item_id"]),
        pair_key=str(row["pair_key"]),
        row=row,
        gold=gold,
        trust=trust,
        script_class=script or script_class(row),
        signal=is_signal(row),
        combined_claims=int(row.get("combined_claims") or 0),
    )


def enru_cell(p: PairRec) -> str:
    return "|".join(
        [
            "signal" if p.signal else "nonsignal",
            "claims" if p.combined_claims > 0 else "zero",
            p.gold,
            path_of(p.row),
        ]
    )


def composition(pairs: Iterable[PairRec]) -> dict[str, Any]:
    """Counts only (no names): marginals over every stratum dimension."""
    ps = list(pairs)
    out: dict[str, Any] = {"n": len(ps)}
    out["gold"] = dict(sorted(Counter(p.gold for p in ps).items()))
    out["trust"] = dict(sorted(Counter(p.trust for p in ps).items()))
    out["signal"] = sum(p.signal for p in ps)
    out["llm_decided"] = sum(is_llm_decided(p.row) for p in ps)
    out["claim_bearing"] = sum(p.combined_claims > 0 for p in ps)
    out["decision_path"] = dict(sorted(Counter(path_of(p.row) for p in ps).items()))
    decided = [p for p in ps if p.gold != "unsure"]
    out["accept_share"] = (
        round(sum(p.gold == "accept" for p in decided) / len(decided), 4) if decided else None
    )
    return out


# ------------------------------------------------------------ owner gold (en/ru)


@dataclass(frozen=True)
class GoldCensus:
    rows_per_set: dict[str, int]
    union_rows: int
    distinct_pair_keys: int
    duplicates_resolved: int
    by_script: dict[str, int]
    gold_by_script: dict[str, dict[str, int]]


def load_owner_gold(root: Path = GOLD_ROOT) -> tuple[list[PairRec], GoldCensus]:
    """The 1,020-pair owner pool, deduped by pair_key (the most recent verdict wins; its row with it)."""
    root = Path(root)
    best: dict[str, tuple[str, dict[str, Any], str]] = {}
    per_set: dict[str, int] = {}
    union = 0
    for name in GOLD_SETS:
        items = _jsonl(root / name / "items.jsonl")
        verdicts = _jsonl(root / name / "verdicts.jsonl")
        by_key: dict[str, dict[str, Any]] = {}
        for v in verdicts:
            if v["pair_key"] in by_key:
                raise BuildError(f"{name}: two verdicts for one pair_key")
            by_key[v["pair_key"]] = v
        per_set[name] = len(items)
        for it in items:
            v = by_key.get(it["pair_key"])
            if v is None:
                raise BuildError(f"{name}: an item has no verdict")
            if v["verdict"] not in OWNER_VERDICTS:
                raise BuildError(f"{name}: verdict {v['verdict']!r} outside {OWNER_VERDICTS}")
            union += 1
            cur = best.get(it["pair_key"])
            if cur is None or str(v["decided_at"]) > cur[0]:
                best[it["pair_key"]] = (str(v["decided_at"]), it, str(v["verdict"]))
    for name in SUBSET_SETS:
        p = root / name / "items.jsonl"
        if p.is_file():
            missing = {r["pair_key"] for r in _jsonl(p)} - best.keys()
            if missing:
                raise BuildError(f"{name}: {len(missing)} pair_keys outside the pool (expected a subset)")
    pairs = [make_pair(row, cast(Gold, verdict), "human-gold") for _, row, verdict in best.values()]
    pairs.sort(key=lambda p: p.pair_key)
    gold_by: dict[str, Counter[str]] = defaultdict(Counter)
    for p in pairs:
        gold_by[p.script_class][p.gold] += 1
    census = GoldCensus(
        rows_per_set=per_set,
        union_rows=union,
        distinct_pair_keys=len(pairs),
        duplicates_resolved=union - len(pairs),
        by_script=dict(sorted(Counter(p.script_class for p in pairs).items())),
        gold_by_script={k: dict(sorted(v.items())) for k, v in sorted(gold_by.items())},
    )
    return pairs, census


def select_proportional[T](
    pool: Sequence[T], n: int, *, cell: Callable[[T], str], key: Callable[[T], str], seed: str
) -> list[T]:
    """Hamilton apportionment of ``n`` over the cells (proportional to their sizes, ties by cell name), then
    the seeded order inside each cell. Everything when the pool fits."""
    ordered = sorted(pool, key=lambda x: _h(seed, key(x)))
    if n >= len(ordered):
        return ordered
    cells: dict[str, list[T]] = defaultdict(list)
    for x in ordered:
        cells[cell(x)].append(x)
    names = sorted(cells)
    alloc = largest_remainder(n, {c: float(len(cells[c])) for c in names}, names)
    chosen = [x for c in names for x in cells[c][: alloc[c]]]
    return sorted(chosen, key=lambda x: _h(seed, key(x)))


def select_en_ru(
    pool: Sequence[PairRec], *, n: int = PER_LANGUAGE, seed: str = SEED
) -> tuple[dict[str, list[PairRec]], dict[str, Any]]:
    out: dict[str, list[PairRec]] = {}
    comp: dict[str, Any] = {}
    for lang in ("en", "ru"):
        lp = [p for p in pool if p.script_class == lang]
        if len(lp) < n:
            raise BuildError(f"{lang}: pool {len(lp)} < target {n}")
        out[lang] = select_proportional(
            lp, n, cell=enru_cell, key=lambda p: p.pair_key, seed=f"{seed}|{lang}"
        )
        comp[lang] = {"pool": composition(lp), "drawn": composition(out[lang])}
    return out, comp


# ------------------------------------------------------------ bundle (zh inputs)


def bundle_file(bundle: Path, rel: str) -> Path | None:
    """``bundle/rel`` verified against the bundle MANIFEST sha; ``None`` when the bundle does not carry it."""
    bundle = Path(bundle)
    files = json.loads((bundle / "MANIFEST.json").read_text(encoding="utf-8"))["files"]
    if rel not in files:
        return None
    p = bundle / rel
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while b := fh.read(1 << 22):
            h.update(b)
    if h.hexdigest() != files[rel]["sha256"]:
        raise BuildError(f"{rel}: sha differs from the bundle MANIFEST")
    return p


def bundle_sha(bundle: Path) -> str:
    return str(json.loads((Path(bundle) / "MANIFEST.json").read_text(encoding="utf-8"))["bundle_sha256"])


def load_han_queue(bundle: Path) -> list[dict[str, Any]]:
    p = bundle_file(bundle, "clone/han_queue.jsonl")
    if p is None:
        raise BuildError("the bundle carries no clone/han_queue.jsonl")
    return _jsonl(p)


OWNER_MISSING_WARNING = (
    "WARNING: the bundle carries no han/han_owner_pairs.jsonl — the owner-judged Han pairs (R-139-3) are not "
    "restored yet, so the zh set is ALL-SILVER for now. Re-run against the post-restore bundle to add them "
    "as human-gold (L2-export REPORT, 'TO FINISH PART (b)')."
)


def load_han_owner(
    bundle: Path, warn: Callable[[str], None] | None = None, *, rule: ZhRule = DEFAULT_ZH_RULE
) -> list[PairRec] | None:
    """The owner-judged Han pairs as human-gold PairRecs, deduped by pair_key (most recent verdict), or
    ``None`` (with :data:`OWNER_MISSING_WARNING`) when the bundle has no ``han/`` export yet."""
    p = bundle_file(bundle, "han/han_owner_pairs.jsonl")
    if p is None:
        (warn or (lambda m: print(m, file=sys.stderr)))(OWNER_MISSING_WARNING)
        return None
    best: dict[str, dict[str, Any]] = {}
    for r in _jsonl(p):
        if r.get("gold") not in OWNER_VERDICTS:
            raise BuildError(f"owner Han row gold {r.get('gold')!r} outside {OWNER_VERDICTS}")
        cur = best.get(r["pair_key"])
        if cur is None or str(r.get("owner_decided_at") or "") > str(cur.get("owner_decided_at") or ""):
            best[r["pair_key"]] = r
    return sorted(
        (make_pair(r, cast(Gold, r["gold"]), "human-gold", script=han_class(r, rule)) for r in best.values()),
        key=lambda p: p.pair_key,
    )


def zh_overdraw(
    queue: Sequence[dict[str, Any]],
    *,
    n: int = ZH_OVERDRAW,
    exclude_keys: Iterable[str] = (),
    seed: str = SEED,
    secondary: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The rows to label: every signal ∩ LLM-decided row (scarce, and they count toward both floors), the rest
    apportioned over signal x LLM x decision path x claim-bearing. Rows whose names/aliases carry no Han (the
    production pair_script reads ref.language / surface, not names) and rows already owner-judged are
    excluded.

    ``secondary``: when the names-zh rows do not fill ``n``, the remaining slots go to production-Han rows
    named in Latin/Cyrillic (signal and LLM first, then signal, then LLM, then the rest, each seeded), so the
    ``pair_script`` zh rule has silver too. The split is reported in the census, never written into a row."""
    ex = set(exclude_keys)
    other: list[dict[str, Any]] = []
    seen: set[str] = set()
    eligible: list[dict[str, Any]] = []
    dropped: Counter[str] = Counter()
    for r in queue:
        if r["pair_key"] in ex:
            dropped["owner_judged"] += 1
        elif r["pair_key"] in seen:
            dropped["duplicate_pair_key"] += 1
        elif script_class(r) != "zh":
            dropped[f"script_{script_class(r)}"] += 1
            seen.add(r["pair_key"])
            if str(r.get("pair_script") or "") == "han":
                other.append(r)
        else:
            seen.add(r["pair_key"])
            eligible.append(r)

    def cell(r: dict[str, Any]) -> str:
        return "|".join(
            [
                "signal" if is_signal(r) else "nonsignal",
                "llm" if is_llm_decided(r) else "nonllm",
                path_of(r),
                "claims" if int(r.get("combined_claims") or 0) > 0 else "zero",
            ]
        )

    def key(r: dict[str, Any]) -> str:
        return str(r["pair_key"])

    both = [r for r in eligible if is_signal(r) and is_llm_decided(r)]
    rest = [r for r in eligible if not (is_signal(r) and is_llm_decided(r))]
    s = f"{seed}|zh-overdraw"
    if len(both) >= n:
        chosen = select_proportional(both, n, cell=cell, key=key, seed=s)
    else:
        chosen = both + select_proportional(rest, n - len(both), cell=cell, key=key, seed=s)
    primary = len(chosen)
    if secondary and len(chosen) < n:
        prio = sorted(
            other,
            key=lambda r: (-(2 * is_signal(r) + is_llm_decided(r)), _h(s, "secondary", key(r))),
        )
        chosen += prio[: n - len(chosen)]
    sec = chosen[primary:]
    chosen.sort(key=lambda r: _h(s, key(r)))
    census = {
        "queue_rows": len(queue),
        "eligible": len(eligible),
        "excluded": dict(sorted(dropped.items())),
        "drawn": len(chosen),
        "drawn_signal": sum(is_signal(r) for r in chosen),
        "drawn_llm_decided": sum(is_llm_decided(r) for r in chosen),
        "drawn_signal_and_llm": sum(is_signal(r) and is_llm_decided(r) for r in chosen),
        "drawn_claim_bearing": sum(int(r.get("combined_claims") or 0) > 0 for r in chosen),
        "drawn_by_path": dict(sorted(Counter(path_of(r) for r in chosen).items())),
        "drawn_names_zh": primary,
        "drawn_secondary_pair_script_han": len(sec),
        "secondary_signal": sum(is_signal(r) for r in sec),
        "secondary_llm_decided": sum(is_llm_decided(r) for r in sec),
    }
    return chosen, census


# ------------------------------------------------------------ blind renders


def render_side(side: Mapping[str, Any]) -> dict[str, Any]:
    """What a labeller sees of one side: names, aliases with language, type, class, description, identifiers
    (when any) and <= 4 claims. NO entity id, status, score, decision path or stratum."""
    out: dict[str, Any] = {
        "name": str(side.get("canonical_name") or ""),
        "aliases": [
            {"alias": _alias(a), "language": str(a.get("language") or "") if isinstance(a, dict) else ""}
            for a in side.get("aliases") or ()
            if _alias(a)
        ],
        "type": str(side.get("entity_type") or ""),
        "class": str(side.get("entity_class") or ""),
        "description": str(side.get("description") or ""),
        "claims": [
            {
                "quote": str(c.get("quote") or ""),
                "attribute": str(c.get("attribute_surface") or ""),
                "value": str(c.get("value_raw") or ""),
                "doc": str(c.get("filename") or ""),
            }
            for c in list(side.get("claims") or ())[:CLAIMS_SHOWN]
        ],
    }
    if side.get("identifiers"):
        out["identifiers"] = dict(side["identifiers"])
    if side.get(
        "passages"
    ):  # the link stage's pairs (build_link): where the documents write the record's names
        out["passages"] = [dict(p) for p in side["passages"]]
    return out


def unit_id(seed: str, pair_key: str) -> str:
    return "u-" + _h(seed, "unit", pair_key)[:16]


def render_unit(uid: str, row: Mapping[str, Any]) -> dict[str, Any]:
    return {"unit_id": uid, "left": render_side(row["left"]), "right": render_side(row["right"])}


_FORBIDDEN_RENDER_KEYS = frozenset(
    {"score", "decision_path", "stratum", "source", "tier", "signal_class", "llm_decided", "decile", "gold"}
)


def assert_blind(obj: Any) -> None:
    """A render must never carry a machine score / decision path / stratum / label key, at any depth."""
    if isinstance(obj, dict):
        bad = _FORBIDDEN_RENDER_KEYS & set(obj)
        if bad:
            raise BuildError(f"render carries forbidden keys {sorted(bad)}")
        for v in obj.values():
            assert_blind(v)
    elif isinstance(obj, list):
        for v in obj:
            assert_blind(v)


def _shard_budget() -> Any:
    """gradekit's canonical shard builder (R-136-69), loaded by path: one copy, never a fork."""
    spec = importlib.util.spec_from_file_location("_kmeval_gradekit_shard_budget", SHARD_BUDGET_PY)
    if spec is None or spec.loader is None:
        raise BuildError(f"cannot load {SHARD_BUDGET_PY}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fill(template: str, **kw: object) -> str:
    out = template
    for k, v in kw.items():
        out = out.replace("{{" + k + "}}", str(v))
    if "{{" in out:
        raise BuildError("prompt template has an unfilled placeholder")
    return out


@dataclass(frozen=True)
class Control:
    """A known-label unit placed first in every shard (canaries-first rule) to measure labeller accuracy."""

    pair_key: str
    row: dict[str, Any]
    expected: Literal["same", "different"]
    origin: str  # "owner-han" | "canary:<file>"


def controls_from(
    owner: Sequence[PairRec] | None, gold_root: Path = GOLD_ROOT, *, seed: str = SEED
) -> list[Control]:
    """Owner-judged Han pairs when the bundle has them (same script as the units), else the canary files."""
    if owner:
        cs = [
            Control(p.pair_key, p.row, "same" if p.gold == "accept" else "different", "owner-han")
            for p in owner
            if p.gold != "unsure"
        ]
    else:
        cs = []
        for fname in CANARY_FILES:
            for r in canary_rows(gold_root / fname):
                exp: Literal["same", "different"] = "same" if r["canary_label"] == "same" else "different"
                cs.append(Control(r["pair_key"], r, exp, f"canary:{fname}"))
    return sorted(cs, key=lambda c: _h(seed, "control", c.pair_key, c.origin))


def stage_labels(
    rows: Sequence[Mapping[str, Any]],
    controls: Sequence[Control],
    out_root: Path,
    *,
    seed: str = SEED,
    passes: Sequence[str] = ("a", "b"),
    budget: int | None = None,
    controls_per_shard: int = CONTROLS_PER_SHARD,
    prompt: Path = LABEL_PROMPT,
) -> dict[str, Any]:
    """W-A1: write ``out/A1-<pass>/shard-NN.{render.jsonl,prompt.md}`` (+ the expected ``.labels.jsonl``
    output path in the prompt) and ``key/a1-key.json``. Units are ordered per pass by a pass-seeded hash,
    packed by bytes, with ``controls_per_shard`` control units first in every shard; every shard set is
    pre-flighted."""
    out_root = require_local_only(out_root)
    sb = _shard_budget()
    budget = min(int(budget or LABEL_BYTE_BUDGET), int(sb.BYTE_BUDGET))
    template = prompt.read_text(encoding="utf-8")
    units: dict[str, dict[str, Any]] = {}
    for r in rows:
        uid = unit_id(seed, str(r["pair_key"]))
        if uid in units:
            raise BuildError("two label rows share a pair_key")
        units[uid] = {"pair_key": str(r["pair_key"]), "render": render_unit(uid, r)}
    unit_keys = {u["pair_key"] for u in units.values()}
    pool = [c for c in controls if c.pair_key not in unit_keys]
    for u in units.values():
        assert_blind(u["render"])
    #: control INSTANCES: one opaque id per (pass, shard, control), so no unit id repeats across shards
    ctl: dict[str, dict[str, Any]] = {}
    key: dict[str, Any] = {"seed": seed, "units": units, "controls": ctl, "passes": {}}
    k_ctl = min(controls_per_shard, len(pool))
    max_ctl = sorted(
        (len(_line(render_unit("u-" + "0" * 16, c.row)).encode()) + 1 for c in pool), reverse=True
    )
    fixed_prompt = len(template.encode("utf-8")) + 600  # + the paths / ids filled into the prompt
    cursor = 0
    for ps in passes:
        pdir = out_root / "out" / f"A1-{ps}"
        pdir.mkdir(parents=True, exist_ok=True)
        order = sorted(units, key=lambda u: _h(seed, "pass", ps, u))
        line = {u: _line(units[u]["render"]).encode("utf-8") for u in order}
        fixed = fixed_prompt + sum(max_ctl[:k_ctl])
        bins = sb.pack_by_bytes([(u, len(line[u]) + 1) for u in order], budget=budget, fixed=fixed)
        shards: list[dict[str, Any]] = []
        staged: dict[str, list[bytes]] = {}
        ctl_lines: set[bytes] = set()
        for i, b in enumerate(bins, 1):
            sid = f"A1-{ps}-{i:02d}"
            cs: list[str] = []
            for _ in range(k_ctl):
                c = pool[cursor % len(pool)]
                cursor += 1
                iid = "u-" + _h(seed, "control", sid, c.pair_key, c.origin)[:16]
                ctl[iid] = {
                    "pair_key": c.pair_key,
                    "expected": c.expected,
                    "origin": c.origin,
                    "pass": ps,
                    "render": render_unit(iid, c.row),
                }
                assert_blind(ctl[iid]["render"])
                cs.append(iid)
            cbytes = [_line(ctl[c]["render"]).encode("utf-8") for c in cs]
            ctl_lines.update(cbytes)
            staged[sid] = [*cbytes, *(line[u] for u in b)]
            shards.append(
                {
                    "shard": sid,
                    "render": str(pdir / f"shard-{i:02d}.render.jsonl"),
                    "prompt": str(pdir / f"shard-{i:02d}.prompt.md"),
                    "output": str(pdir / f"shard-{i:02d}.labels.jsonl"),
                    "unit_ids": [*cs, *b],
                    "controls": cs,
                }
            )
        problems = sb.preflight(
            staged,
            lambda x, _c=frozenset(ctl_lines): x in _c,
            fixed=fixed_prompt,
            budget=budget,
            min_canaries=min(1, k_ctl),
        )
        if problems:
            raise BuildError(f"shard pre-flight refused: {problems[:3]}")
        for sh in shards:
            Path(sh["render"]).write_bytes(b"".join(x + b"\n" for x in staged[sh["shard"]]))
            Path(sh["prompt"]).write_text(
                _fill(
                    template,
                    SHARD_ID=sh["shard"],
                    N_UNITS=len(sh["unit_ids"]),
                    RENDER_PATH=sh["render"],
                    OUTPUT_PATH=sh["output"],
                ),
                encoding="utf-8",
            )
        key["passes"][ps] = shards
    kdir = out_root / "key"
    kdir.mkdir(parents=True, exist_ok=True)
    (kdir / "a1-key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {
        "units": len(units),
        "controls_available": len(pool),
        "control_instances": len(ctl),
        "shards": {ps: len(key["passes"][ps]) for ps in passes},
        "shard_bytes": {ps: [Path(s["render"]).stat().st_size for s in key["passes"][ps]] for ps in passes},
    }


# ------------------------------------------------------------ label records


Basis = Literal[
    "name_variant",
    "translation_or_transliteration",
    "alias_or_identifier_match",
    "claims_corroborate",
    "homonym",
    "version_or_edition",
    "instance_or_subset",
    "part_or_component",
    "hypernym_or_hyponym",
    "different_type_or_role",
    "insufficient_evidence",
    "other",
]


class LabelRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unit_id: str
    label: Literal["same", "different", "unsure"]
    basis: Basis
    note: str = ""


def read_records(path: Path, expected_ids: Sequence[str]) -> dict[str, LabelRecord]:
    """One shard's output, validated: closed schema, every expected unit exactly once, nothing else."""
    p = Path(path)
    if not p.is_file():
        raise BuildError(f"{p.name}: output missing")
    recs: dict[str, LabelRecord] = {}
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            r = LabelRecord.model_validate_json(line)
        except ValueError as exc:
            raise BuildError(f"{p.name}:{n}: invalid record ({type(exc).__name__})") from exc
        if len(r.note) > NOTE_MAX:
            raise BuildError(f"{p.name}:{n}: note over {NOTE_MAX} chars")
        if r.unit_id in recs:
            raise BuildError(f"{p.name}:{n}: duplicate unit")
        recs[r.unit_id] = r
    want = set(expected_ids)
    if set(recs) != want:
        raise BuildError(
            f"{p.name}: {len(want - set(recs))} units missing, {len(set(recs) - want)} unexpected units"
        )
    return recs


def read_pass(shards: Sequence[Mapping[str, Any]]) -> dict[str, LabelRecord]:
    out: dict[str, LabelRecord] = {}
    for sh in shards:
        recs = read_records(Path(sh["output"]), sh["unit_ids"])
        if set(recs) & set(out):
            raise BuildError("a unit was labelled in two shards of one pass")
        out.update(recs)
    return out


def _load_key(out_root: Path, name: str) -> dict[str, Any]:
    p = Path(out_root) / "key" / name
    if not p.is_file():
        raise BuildError(f"{p}: missing (stage the wave first)")
    return json.loads(p.read_text(encoding="utf-8"))


def stage_reconcile(
    out_root: Path, *, seed: str = SEED, budget: int | None = None, prompt: Path = ADJUDICATE_PROMPT
) -> dict[str, Any]:
    """W-A2: the units the two A1 passes labelled differently, each with both records (order seeded), sharded
    by bytes into ``out/A2/`` with one adj_adjudicate_v1 prompt per shard; ``key/a2-key.json``."""
    out_root = require_local_only(out_root)
    key = _load_key(out_root, "a1-key.json")
    a, b = read_pass(key["passes"]["a"]), read_pass(key["passes"]["b"])
    units = key["units"]
    dis = sorted((u for u in units if a[u].label != b[u].label), key=lambda u: _h(seed, "a2", u))
    sb = _shard_budget()
    budget = min(int(budget or LABEL_BYTE_BUDGET), int(sb.BYTE_BUDGET))
    template = prompt.read_text(encoding="utf-8")
    pdir = out_root / "out" / "A2"
    pdir.mkdir(parents=True, exist_ok=True)
    line: dict[str, bytes] = {}
    for u in dis:
        recs = [a[u], b[u]]
        if int(_h(seed, "a2-swap", u)[:2], 16) % 2:
            recs.reverse()
        unit = {
            **units[u]["render"],
            "labeller_x": {"label": recs[0].label, "basis": recs[0].basis, "note": recs[0].note},
            "labeller_y": {"label": recs[1].label, "basis": recs[1].basis, "note": recs[1].note},
        }
        line[u] = _line(unit).encode("utf-8")
    fixed = len(template.encode("utf-8")) + 600
    bins = sb.pack_by_bytes([(u, len(line[u]) + 1) for u in dis], budget=budget, fixed=fixed) if dis else []
    shards = []
    for i, bn in enumerate(bins, 1):
        sh = {
            "shard": f"A2-{i:02d}",
            "render": str(pdir / f"shard-{i:02d}.render.jsonl"),
            "prompt": str(pdir / f"shard-{i:02d}.prompt.md"),
            "output": str(pdir / f"shard-{i:02d}.labels.jsonl"),
            "unit_ids": list(bn),
            "controls": [],
        }
        problems = sb.preflight(
            {sh["shard"]: [line[u] for u in bn]}, lambda _x: False, fixed=fixed, budget=budget, min_canaries=0
        )
        if problems:
            raise BuildError(f"A2 pre-flight refused: {problems[:3]}")
        Path(sh["render"]).write_bytes(b"".join(line[u] + b"\n" for u in bn))
        Path(sh["prompt"]).write_text(
            _fill(
                template,
                SHARD_ID=sh["shard"],
                N_UNITS=len(bn),
                RENDER_PATH=sh["render"],
                OUTPUT_PATH=sh["output"],
            ),
            encoding="utf-8",
        )
        shards.append(sh)
    (out_root / "key" / "a2-key.json").write_text(
        json.dumps({"seed": seed, "shards": shards}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    return {"units": len(units), "agree": len(units) - len(dis), "disagree": len(dis), "shards": len(shards)}


def final_labels(out_root: Path) -> tuple[dict[str, str], dict[str, Any]]:
    """``{pair_key: label}``: the A1 label where both passes agree, else the A2 label; control accuracy a
    pass."""
    out_root = Path(out_root)
    key = _load_key(out_root, "a1-key.json")
    a, b = read_pass(key["passes"]["a"]), read_pass(key["passes"]["b"])
    units: dict[str, Any] = key["units"]
    dis = [u for u in units if a[u].label != b[u].label]
    a2: dict[str, LabelRecord] = {}
    if dis:
        k2 = _load_key(out_root, "a2-key.json")
        a2 = read_pass(k2["shards"])
        if set(a2) != set(dis):
            raise BuildError("A2 outputs do not cover exactly the A1 disagreements (re-stage A2)")
    labels = {units[u]["pair_key"]: (a2[u] if u in a2 else a[u]).label for u in units}
    ctl = key["controls"]
    control_stats: dict[str, dict[str, int]] = {}
    for ps, recs in (("a", a), ("b", b)):
        st: Counter[str] = Counter()
        for c, meta in ctl.items():
            if meta["pass"] == ps and c in recs:
                lab = recs[c].label
                st["shown"] += 1
                st["correct" if lab == meta["expected"] else ("unsure" if lab == "unsure" else "wrong")] += 1
        control_stats[ps] = dict(sorted(st.items()))
    final = Counter(labels.values())
    return labels, {
        "units": len(units),
        "a1_agree": len(units) - len(dis),
        "a1_agreement_rate": round((len(units) - len(dis)) / len(units), 4) if units else None,
        "a1_label_counts": {
            ps: dict(sorted(Counter(r[u].label for u in units).items())) for ps, r in (("a", a), ("b", b))
        },
        "a2_adjudicated": len(dis),
        "a2_label_counts": dict(sorted(Counter(r.label for r in a2.values()).items())),
        "final_label_counts": dict(sorted(final.items())),
        "kept": len(units) - final["unsure"],
        "dropped_unsure": final["unsure"],
        "controls": control_stats,
    }


def finalize(
    out_root: Path, rows_by_key: Mapping[str, dict[str, Any]], *, rule: ZhRule = DEFAULT_ZH_RULE
) -> tuple[list[PairRec], dict[str, Any]]:
    """:func:`final_labels` as pairs: ``unsure`` is dropped; same -> accept, different -> reject; trust =
    silver."""
    labels, stats = final_labels(out_root)
    kept: list[PairRec] = []
    for pair_key, lab in sorted(labels.items()):
        if lab == "unsure":
            continue
        row = rows_by_key.get(pair_key)
        if row is None:
            raise BuildError("a labelled unit's row is not in the supplied queue rows")
        kept.append(make_pair(row, cast(Gold, LABEL_GOLD[lab]), "silver", script=han_class(row, rule)))
    return kept, stats


# ------------------------------------------------------------ zh selection


def select_zh(
    owner: Sequence[PairRec],
    silver: Sequence[PairRec],
    *,
    n: int = PER_LANGUAGE,
    floor: float = FLOOR_SHARE,
    target_accept_share: float | None = None,
    max_owner: int | None = None,
    seed: str = SEED,
) -> tuple[list[PairRec], dict[str, Any]]:
    """The zh set (plan §4 item 5): the most owner pairs (human-gold) the floors leave room for, then silver.

    Hard: LLM-decided >= ceil(floor*n) and signal >= ceil(floor*n). Owner pairs that help neither floor are
    dropped first (accepts before rejects, seeded), so the confirmed false merge(s) stay. Silver: the
    floor-mandated signal-and-LLM / signal-only / LLM-only picks, then any silver; every pick prefers the
    label that moves the accept share toward ``target_accept_share``. ``max_owner`` caps the owner pairs (an
    owner/controller choice)."""
    if any(p.script_class != "zh" for p in [*owner, *silver]):
        raise BuildError("select_zh got a non-zh pair")
    s = f"{seed}|zh-select"
    okeys = {p.pair_key for p in owner}
    silver = [p for p in silver if p.pair_key not in okeys]
    cap = len(owner) if max_owner is None else max(0, min(len(owner), max_owner))
    n_eff = min(n, cap + len(silver))
    need = math.ceil(floor * n_eff)

    def helps(p: PairRec) -> int:
        return int(p.signal) + int(is_llm_decided(p.row))

    # keep order: most useful first; drop from the tail
    keep_order = sorted(owner, key=lambda p: (-helps(p), p.gold == "accept", _h(s, "owner", p.pair_key)))
    cats: dict[str, list[PairRec]] = {"both": [], "sig": [], "llm": [], "none": []}
    for p in sorted(silver, key=lambda p: _h(s, "silver", p.pair_key)):
        sig, llm = p.signal, is_llm_decided(p.row)
        cats["both" if sig and llm else "sig" if sig else "llm" if llm else "none"].append(p)

    plan: tuple[int, int, int, int] | None = None
    for k in range(min(cap, n_eff), -1, -1):
        sub = keep_order[:k]
        sig_def = max(0, need - sum(p.signal for p in sub))
        llm_def = max(0, need - sum(is_llm_decided(p.row) for p in sub))
        x = min(len(cats["both"]), max(sig_def, llm_def))
        a_need, l_need = max(0, sig_def - x), max(0, llm_def - x)
        if a_need > len(cats["sig"]) or l_need > len(cats["llm"]):
            continue
        slots = n_eff - k
        if x + a_need + l_need > slots or slots > len(silver):
            continue
        plan = (k, x, a_need, l_need)
        break
    floors_met = plan is not None
    if plan is None:  # best effort: as many owner pairs as fit, every scarce silver pair first
        k = min(cap, n_eff)
        slots = n_eff - k
        x = min(len(cats["both"]), slots)
        a_need = min(len(cats["sig"]), slots - x)
        l_need = min(len(cats["llm"]), slots - x - a_need)
        plan = (k, x, a_need, l_need)
    k, x, a_need, l_need = plan
    chosen = list(keep_order[:k])
    target = None if target_accept_share is None else round(target_accept_share * n_eff)

    def pick(pool: list[PairRec], m: int) -> None:
        for _ in range(m):
            if not pool:
                return
            acc = sum(p.gold == "accept" for p in chosen)
            want = "accept" if target is not None and acc < target else "reject"
            if target is None:
                p = pool.pop(0)
            else:
                i = next((i for i, q in enumerate(pool) if q.gold == want), 0)
                p = pool.pop(i)
            chosen.append(p)

    pick(cats["both"], x)
    pick(cats["sig"], a_need)
    pick(cats["llm"], l_need)
    rest = sorted(
        [p for c in ("both", "sig", "llm", "none") for p in cats[c]],
        key=lambda p: _h(s, "silver", p.pair_key),
    )
    pick(rest, n_eff - len(chosen))
    chosen.sort(key=lambda p: _h(s, "final", p.pair_key))
    comp = composition(chosen)
    comp.update(
        {
            "target_n": n,
            "floor_each": need,
            "floors_met": floors_met and comp["signal"] >= need and comp["llm_decided"] >= need,
            "owner_available": len(owner),
            "owner_included": k,
            "silver_available": len(silver),
            "silver_included": len(chosen) - k,
            "target_accept_share": target_accept_share,
        }
    )
    return chosen, comp


# ------------------------------------------------------------ batches + packs


def make_batches(
    pairs: Sequence[PairRec],
    language: Literal["en", "ru", "zh"],
    *,
    prefix: str = "adj",
    seed: str = SEED,
    canary: bool = False,
    size: int = BATCH,
) -> list[AdjudicationItem]:
    """Frozen batches of ``size`` pairs (the last may be short), one language, seeded order (OI-69)."""
    ordered = sorted(pairs, key=lambda p: _h(seed, "batch", prefix, language, p.pair_key, p.item_id))
    return [
        AdjudicationItem(
            item_id=f"{prefix}-{language}-{i // size + 1:03d}",
            language=language,
            canary=canary,
            pairs=list(ordered[i : i + size]),
        )
        for i in range(0, len(ordered), size)
    ]


def check_production_load(items: Sequence[AdjudicationItem]) -> int:
    """Every pair row loads through production ``campaign.packs_from_manifest`` (no DB) and keeps its
    pair_key; item ids are unique across the pack (packs are keyed by item_id)."""
    from km.claims.adjudication.campaign import pack_pair_key, packs_from_manifest

    rows = [p.row for it in items for p in it.pairs]
    ids = [str(r["item_id"]) for r in rows]
    if len(set(ids)) != len(ids):
        raise BuildError(f"{len(ids) - len(set(ids))} duplicate pair item_ids in one pack")
    with tempfile.TemporaryDirectory(prefix="kmeval-adj-") as td:
        p = Path(td) / "m.jsonl"
        p.write_text("".join(_line(r) + "\n" for r in rows), encoding="utf-8")
        packs = packs_from_manifest(p)
    if len(packs) != len(rows):
        raise BuildError("packs_from_manifest dropped rows")
    by_id = {p.item_id: p for it in items for p in it.pairs}
    bad = sum(
        by_id[i].pair_key not in (pack_pair_key(pk), written_key(by_id[i].row or {}))
        for i, pk in packs.items()
    )
    if bad:
        raise BuildError(f"{bad} rows re-key to a different pair_key through production")
    return len(packs)


def budget_tokens(items: Sequence[AdjudicationItem]) -> int:
    pairs = [p for it in items for p in it.pairs]
    base = len(items) * REPLICATES * TOKENS_PER_BATCH_CALL
    verifier = VERIFIER_TOKENS_PER_PAIR * len(pairs)
    han = HAN_RETRY_TOKENS_PER_PAIR * sum(p.script_class == "zh" for p in pairs)
    return int(math.ceil(base + verifier + han))


DEVIATIONS = {
    "D7": Deviation(
        id="D7",
        title="Uncertified endpoint permitted",
        production="CampaignConfig.load refuses an engine root != [adjudication].certified_root",
        kmeval="CampaignConfig.load(..., allow_uncertified=True); the candidate root is read and recorded",
        reason="candidates are uncertified (DESIGN §4.4 D7)",
    ),
    "D8": Deviation(
        id="D8",
        title="Han adjudication is not a production path",
        production="ADJUDICATION_READY[HAN] = False (certified.py; R-104-5)",
        kmeval="zh pairs are adjudicated; the zh suite measures readiness, not current production behaviour",
        reason="requirement 8 (DESIGN §4.4 D8)",
    ),
}


def _items_bytes(items: Sequence[BaseModel]) -> bytes:
    # byte-identical to kmeval.packs.write_pack's serialization (asserted after the write)
    lines = [json.dumps(i.model_dump(mode="json"), ensure_ascii=False, sort_keys=True) for i in items]
    return ("\n".join(lines) + "\n").encode("utf-8")


def prompt_shas() -> dict[str, str]:
    from km.claims.adjudication.packs import MERGE_SYSTEM_PROMPT

    return {
        "MERGE_SYSTEM_PROMPT": sha256_bytes(MERGE_SYSTEM_PROMPT.encode("utf-8")),
        "adj_label_v1": sha256_bytes(LABEL_PROMPT.read_bytes()),
        "adj_adjudicate_v1": sha256_bytes(ADJUDICATE_PROMPT.read_bytes()),
    }


def write_adjudication_pack(
    packs_root: Path,
    items: Sequence[AdjudicationItem],
    *,
    km_sha: str,
    source_bundle_sha: str | None,
    name: str = "adjudication",
    version: int = 1,
    notes: str = "",
    composition_: Mapping[str, Any] | None = None,
) -> tuple[Path, Manifest]:
    """``kmeval.packs.write_pack`` into ``packs_root/kmeval-<name>-v<N>-<sha8>/`` (sha8 of items.jsonl)."""
    packs_root = require_local_only(packs_root)
    if not items:
        raise BuildError("no items")
    check_production_load(items)
    sha8 = sha256_bytes(_items_bytes(items))[:8]
    pack_id = f"kmeval-{name}-v{version}-{sha8}"
    langs = {p.script_class for it in items for p in it.pairs}
    devs = [DEVIATIONS["D7"], *([DEVIATIONS["D8"]] if "zh" in langs else [])]
    calib: dict[str, Any] = {"composition": dict(composition_)} if composition_ else {}
    root = packs_root / pack_id
    m = write_pack(
        root,
        {
            "pack_id": pack_id,
            "suite": "adjudication",
            "version": version,
            "km_sha": km_sha,
            "prompt_shas": prompt_shas(),
            "source_bundle_sha": source_bundle_sha,
            "deviations": devs,
            "budget_output_tokens": budget_tokens(items),
            "calibration": calib,
            "notes": notes,
        },
        list(items),
    )
    if m.items_sha256[:8] != sha8:
        raise BuildError("write_pack serialization drifted from the pack-id sha")
    return root, m


# ------------------------------------------------------------ canaries


def written_key(row: Mapping[str, Any]) -> str:
    """A pair's key as it was made before km romanised a Cyrillic name in it (OI-1395). It differs only for
    canaries: their names were written by hand, and a store held no Cyrillic name."""
    from km.claims.adjudication.pair_key import pair_key_from_sides

    return pair_key_from_sides(row["left"], row["right"], as_written=True)


def canary_rows(path: Path) -> list[dict[str, Any]]:
    """Canary records in the packs_from_manifest row shape (pair_key derived through production when
    absent)."""
    from km.claims.adjudication.pair_key import pair_key_from_sides

    out = []
    for r in _jsonl(path):
        lab = str(r.get("label") or "").lower()
        if lab not in CANARY_GOLD:
            raise BuildError(f"{Path(path).name}: canary label {lab!r}")
        pk = pair_key_from_sides(r["left"], r["right"])
        if (own := r.get("pair_key")) and own not in (pk, written_key(r)):
            raise BuildError(f"{Path(path).name}: a canary pair_key does not re-derive")
        out.append(
            {
                "item_id": str(r["canary_id"]),
                "pair_key": own or pk,  # the recorded one stays: label rounds hold it (OI-1395)
                "stratum": f"canary:{r.get('source') or ''}",
                "decision_path": None,
                "source": "canary",
                "combined_claims": int(r["left"].get("claim_count") or 0)
                + int(r["right"].get("claim_count") or 0),
                "canary_file": Path(path).name,
                "canary_label": lab,
                "tags": list(r.get("tags") or ()),
                "left": r["left"],
                "right": r["right"],
            }
        )
    return out


def canary_items(
    gold_root: Path = GOLD_ROOT, *, seed: str = SEED
) -> tuple[list[AdjudicationItem], dict[str, Any]]:
    """The secondary safety suite: canaries.jsonl + canaries-boundary-v2.jsonl, canary=True, trust per file,
    batches homogeneous in script class. ``mixed`` batches carry language ``en`` (their names are Latin; the
    contract's Language has no ``mixed``); their PairRec.script_class stays ``mixed``."""
    pairs: list[PairRec] = []
    per_file: dict[str, dict[str, int]] = {}
    for fname, trust in CANARY_FILES.items():
        rows = canary_rows(gold_root / fname)
        ps = [make_pair(r, cast(Gold, CANARY_GOLD[r["canary_label"]]), trust) for r in rows]
        per_file[fname] = {
            "rows": len(ps),
            **{f"script_{k}": v for k, v in Counter(p.script_class for p in ps).items()},
        }
        pairs += ps
    items: list[AdjudicationItem] = []
    for sc in ("en", "ru", "zh", "mixed"):
        grp = [p for p in pairs if p.script_class == sc]
        if grp:
            lang = cast(Literal["en", "ru", "zh"], "en" if sc == "mixed" else sc)
            items += make_batches(grp, lang, prefix=f"canary-{sc}", seed=seed, canary=True)
    comp = {
        "per_file": per_file,
        "by_script": dict(sorted(Counter(p.script_class for p in pairs).items())),
        "gold": dict(sorted(Counter(p.gold for p in pairs).items())),
        "batches": len(items),
        "distinct_pair_keys": len({p.pair_key for p in pairs}),
        "pairs": len(pairs),
    }
    return items, comp


# ------------------------------------------------------------ CLI


def _km_sha() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("stage-a1", "stage-a2", "pack", "canaries"):
        sp = sub.add_parser(name)
        sp.add_argument("--out", type=Path, default=DEFAULT_OUT)
        sp.add_argument("--gold-root", type=Path, default=GOLD_ROOT)
        sp.add_argument("--seed", default=SEED)
        if name in ("stage-a1", "pack"):
            sp.add_argument("--bundle", type=Path, required=True)
        if name == "pack":
            sp.add_argument("--km-sha", default=None)
            sp.add_argument(
                "--with-zh", action="store_true", help="finalize the labelled zh part and append it"
            )
            sp.add_argument("--max-owner", type=int, default=None)
            sp.add_argument("--zh-rule", choices=ZH_RULES, default=DEFAULT_ZH_RULE)
    a = ap.parse_args(argv)
    out = require_local_only(a.out)
    report: dict[str, Any] = {"cmd": a.cmd}
    if a.cmd == "stage-a1":
        owner = load_han_owner(a.bundle)
        queue = load_han_queue(a.bundle)
        rows, census = zh_overdraw(queue, exclude_keys=[p.pair_key for p in owner or ()], seed=a.seed)
        report["overdraw"] = census
        report["owner_pairs"] = (
            None
            if owner is None
            else {
                **composition(owner),
                "by_script_names_rule": dict(sorted(Counter(p.script_class for p in owner).items())),
            }
        )
        report["stage"] = stage_labels(rows, controls_from(owner, a.gold_root, seed=a.seed), out, seed=a.seed)
    elif a.cmd == "stage-a2":
        report["stage"] = stage_reconcile(out, seed=a.seed)
    elif a.cmd == "pack":
        pool, census = load_owner_gold(a.gold_root)
        report["owner_gold_census"] = census.__dict__
        enru, comp = select_en_ru(pool, seed=a.seed)
        report["en_ru"] = comp
        items = make_batches(enru["en"], "en", seed=a.seed) + make_batches(enru["ru"], "ru", seed=a.seed)
        notes = "en/ru: owner gold (human-gold). zh: NOT YET APPENDED (labels pending)."
        if a.with_zh:
            owner_all = load_han_owner(a.bundle, rule=a.zh_rule) or []
            owner = [p for p in owner_all if p.script_class == "zh"]
            queue = {r["pair_key"]: r for r in load_han_queue(a.bundle)}
            silver_all, fstats = finalize(out, queue, rule=a.zh_rule)
            silver = [p for p in silver_all if p.script_class == "zh"]
            fstats["zh_rule"] = a.zh_rule
            fstats["owner_not_zh_under_rule"] = len(owner_all) - len(owner)
            fstats["silver_not_zh_under_rule"] = len(silver_all) - len(silver)
            report["zh_labels"] = fstats
            target = comp["en"]["drawn"]["accept_share"] + comp["ru"]["drawn"]["accept_share"]
            zh, zcomp = select_zh(
                owner, silver, target_accept_share=target / 2, max_owner=a.max_owner, seed=a.seed
            )
            zcomp["zh_rule"] = a.zh_rule
            report["zh"] = zcomp
            items += make_batches(zh, "zh", seed=a.seed)
            notes = (
                "en/ru: owner gold (human-gold). zh: owner-judged Han pairs (human-gold) + silver "
                "(two blind Opus labellers + Fable adjudication; unsure dropped; R-139-7)."
            )
        root, m = write_adjudication_pack(
            out / "packs",
            items,
            km_sha=a.km_sha or _km_sha(),
            source_bundle_sha=bundle_sha(a.bundle),
            notes=notes,
            composition_={k: v for k, v in report.items() if k in ("en_ru", "zh")},
        )
        report["pack"] = {
            "pack_id": m.pack_id,
            "items": len(items),
            "counts": m.counts,
            "budget_output_tokens": m.budget_output_tokens,
            "path": str(root),
        }
    else:
        items, comp = canary_items(a.gold_root, seed=a.seed)
        root, m = write_adjudication_pack(
            out / "packs",
            items,
            km_sha=_km_sha(),
            source_bundle_sha=None,
            name="adjudication-canaries",
            notes="canary safety suite: canaries.jsonl + canaries-boundary-v2.jsonl (trust per file).",
            composition_=comp,
        )
        report["canaries"] = comp
        report["pack"] = {
            "pack_id": m.pack_id,
            "items": len(items),
            "counts": m.counts,
            "budget_output_tokens": m.budget_output_tokens,
            "path": str(root),
        }
    (out / "reports").mkdir(parents=True, exist_ok=True)
    (out / "reports" / f"{a.cmd}.json").write_text(json.dumps(report, indent=2, default=str) + "\n", "utf-8")
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
