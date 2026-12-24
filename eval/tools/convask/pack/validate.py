"""The code VALIDATOR of authored conversations and of assembled pack items (plan §5 CARDS+PACK row 2).

Two levels:

* :func:`validate_authored` — one author (or audit ``fixed``) record against its seed: the closed author schema, the
  turn plan, gold sources inside the passage set, ``{focus_n}`` placement, no run-time source number in any user text,
  fact-id discipline, excerpts copied verbatim and UNIQUE in the named passage, reshape = the previous turn's sources and
  facts, the correction record. Mechanics only; the Fable audit judges meaning.
* :func:`validate_item` — one pack item: first the DRIVER's own parser (``convask.pack_schema.parse_items``), then the
  kit's content rules against the chunk texts it names (re-run on the frozen pack: every excerpt occurs exactly once in
  exactly one of its turn's gold chunks).

Pure: no DB, model or network.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from convask.pack.draw import SeedSet
from convask.pack.schema import (
    EXPECTED_KIND_OF,
    FACT_ID,
    FOCUS_ALLOWED,
    FOCUS_REQUIRED,
    FOCUS_TOKEN,
    driver_problems,
    fact_ids,
)
from convask.pack.shards import passage_ids

AUTHOR_KEYS = frozenset({"unit_id", "turns", "corrections"})
AUTHOR_TURN_KEYS = frozenset(
    {"user_text", "follow_up_type", "gold_sources", "focus_gold_source", "checklist"}
)
AUTHOR_FACT_KEYS = frozenset({"fact_id", "statement", "passage_id", "excerpt"})
AUTHOR_CORRECTION_KEYS = frozenset({"turn", "fact_id", "supersedes"})
REFUSAL_CLASSES = frozenset(
    {"boilerplate", "insufficient_facts", "not_conversational", "type_not_supported"}
)

#: Checklist size bounds per turn type (inclusive): turn 0 is the question a whole answer is built on.
FACTS_BOUNDS: Mapping[str, tuple[int, int]] = {"initial": (2, 5)}
FACTS_BOUNDS_DEFAULT = (1, 4)
MIN_EXCERPT_CHARS = 4
#: A run-time source number in user text: "[3]", "source 3", "источник 3", "来源 3", "fuente 3".
_RUNTIME_NUMBER = re.compile(
    r"\[\s*\d+\s*\]|(?i:\b(?:source|sources|источник\w*|fuente|fuentes)\s*#?\s*\d+)|来源\s*\d+"
)
#: A render passage id ("p3") in user text; only ids the unit actually carries count (review r1 F12: "p95 latency").
_PASSAGE_ID = re.compile(r"(?<![\w-])p(\d+)(?![\w-])")
_CYRILLIC = re.compile(r"[\u0400-\u04FF]")
_HAN = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF]")
_LATIN = re.compile(r"[A-Za-zÀ-ÿ]")


@dataclass
class Validation:
    status: str  # authored | refused | invalid
    problems: list[str] = field(default_factory=list)
    refusal: str | None = None


def script_problem(text: str, language: str) -> str | None:
    """A cheap script check of a user text against its conversation language."""
    t = text.replace(FOCUS_TOKEN, " ")
    if language == "zh" and not _HAN.search(t):
        return "zh user text carries no Han character"
    if language == "ru" and not _CYRILLIC.search(t):
        return "ru user text carries no Cyrillic character"
    if language in ("en", "es"):
        if _CYRILLIC.search(t) or _HAN.search(t):
            return f"{language} user text carries Cyrillic or Han characters"
        if not _LATIN.search(t):
            return f"{language} user text carries no Latin letter"
    return None


def user_text_problems(
    text: str, follow_up_type: str, language: str, n_passages: int = 0
) -> list[str]:
    """Mechanical user-text rules; ``n_passages`` = the unit's passage count (p1..pN are its render ids; 0 at item
    level, where no render id exists)."""
    out: list[str] = []
    n_focus = text.count(FOCUS_TOKEN)
    if follow_up_type == "drilldown_named" and n_focus != 1:
        out.append(
            f"drilldown_named user text must carry {FOCUS_TOKEN} exactly once (has {n_focus})"
        )
    if follow_up_type != "drilldown_named" and n_focus:
        out.append(f"{follow_up_type} user text must not carry {FOCUS_TOKEN}")
    m = _RUNTIME_NUMBER.search(text.replace(FOCUS_TOKEN, " "))
    if m:
        out.append(f"user text names a run-time source number or passage id ({m.group(0)!r})")
    pm = next((x for x in _PASSAGE_ID.finditer(text) if 1 <= int(x.group(1)) <= n_passages), None)
    if pm:
        out.append(f"user text names a run-time source number or passage id ({pm.group(0)!r})")
    sp = script_problem(text, language)
    if sp:
        out.append(sp)
    return out


def _excerpt_problem(excerpt: str, text: str) -> str | None:
    if len(excerpt.strip()) < MIN_EXCERPT_CHARS:
        return f"excerpt shorter than {MIN_EXCERPT_CHARS} characters"
    n = text.count(excerpt)
    if n == 0:
        return "excerpt is not a verbatim substring of its passage"
    if n > 1:
        return f"excerpt occurs {n} times in its passage (must be unique)"
    return None


def validate_authored(seed: SeedSet, rec: Any) -> Validation:  # noqa: C901 — one rule list, read top to bottom
    if not isinstance(rec, dict):
        return Validation("invalid", ["record is not an object"])
    r: dict[str, Any] = rec  # pyright: ignore[reportUnknownVariableType]
    if r.get("unit_id") != seed.seed_id:
        return Validation("invalid", [f"unit_id {r.get('unit_id')!r} != {seed.seed_id!r}"])
    if "refused" in r:
        cls = r["refused"]
        extra = set(r) - {"unit_id", "refused", "type"}
        if cls not in REFUSAL_CLASSES or extra:
            return Validation(
                "invalid", [f"malformed refusal (class {cls!r}, extra keys {sorted(extra)})"]
            )
        if cls == "type_not_supported" and r.get("type") not in seed.plan:
            return Validation("invalid", ["type_not_supported refusal names no planned type"])
        return Validation("refused", refusal=str(cls))
    p: list[str] = []
    if frozenset(r) != AUTHOR_KEYS:
        return Validation("invalid", [f"record keys {sorted(r)} != {sorted(AUTHOR_KEYS)}"])
    turns = r["turns"]
    if not isinstance(turns, list) or len(turns) != len(seed.plan):  # pyright: ignore[reportUnknownArgumentType]
        return Validation("invalid", [f"turns must be a list of {len(seed.plan)} (the plan)"])
    texts = {pid: c.text for pid, c in zip(passage_ids(seed), seed.chunks, strict=True)}
    seen_ids: set[str] = set()
    used_pairs: set[tuple[str, str]] = set()
    turn_facts: list[
        dict[str, tuple[str, str, str]]
    ] = []  # per turn: fact_id -> (statement, passage, excerpt)
    turn_gold: list[set[str]] = []
    for i, t in enumerate(turns):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        where = f"turn {i}"
        if not isinstance(t, dict) or frozenset(t) != AUTHOR_TURN_KEYS:  # pyright: ignore[reportUnknownArgumentType]
            p.append(f"{where}: keys must be {sorted(AUTHOR_TURN_KEYS)}")
            turn_facts.append({})
            turn_gold.append(set())
            continue
        td: dict[str, Any] = t  # pyright: ignore[reportUnknownVariableType]
        ftype = td["follow_up_type"]
        if ftype != seed.plan[i]:
            p.append(f"{where}: follow_up_type {ftype!r} != plan {seed.plan[i]!r}")
        if not isinstance(td["user_text"], str) or not td["user_text"].strip():
            p.append(f"{where}: empty user_text")
        else:
            p.extend(
                f"{where}: {x}"
                for x in user_text_problems(
                    td["user_text"], str(ftype), seed.conversation_language, len(seed.chunks)
                )
            )
        gold = td["gold_sources"]
        if not isinstance(gold, list) or not gold or not all(isinstance(g, str) for g in gold):  # pyright: ignore[reportUnknownVariableType]
            p.append(f"{where}: gold_sources must be a non-empty list of passage ids")
            gold = []
        gl: list[str] = list(gold)  # pyright: ignore[reportUnknownArgumentType]
        if len(set(gl)) != len(gl):
            p.append(f"{where}: duplicate gold source")
        bad = [g for g in gl if g not in texts]
        if bad:
            p.append(f"{where}: gold sources not in the passage set: {bad}")
        gset = set(gl)
        earlier_gold: set[str] = set().union(*turn_gold) if turn_gold else set()
        focus = td["focus_gold_source"]
        if ftype in FOCUS_REQUIRED and focus is None:
            p.append(f"{where}: {ftype} requires focus_gold_source")
        if focus is not None:
            if ftype not in FOCUS_ALLOWED:
                p.append(f"{where}: {ftype} must have focus_gold_source null")
            elif focus not in earlier_gold:
                p.append(
                    f"{where}: focus_gold_source {focus!r} is not a gold source of an earlier turn"
                )
        if ftype == "reshape" and i > 0 and gset != turn_gold[i - 1]:
            p.append(f"{where}: reshape gold_sources must equal the previous turn's")
        cl = td["checklist"]
        facts: dict[str, tuple[str, str, str]] = {}
        if not isinstance(cl, list):
            p.append(f"{where}: checklist must be a list")
            cl = []
        lo, hi = FACTS_BOUNDS.get(str(ftype), FACTS_BOUNDS_DEFAULT)
        if not lo <= len(cl) <= hi:  # pyright: ignore[reportUnknownArgumentType]
            p.append(f"{where}: {len(cl)} facts, want {lo}-{hi}")  # pyright: ignore[reportUnknownArgumentType]
        for f in cl:  # pyright: ignore[reportUnknownVariableType]
            if (
                not isinstance(f, dict)
                or frozenset(f) != AUTHOR_FACT_KEYS
                or not all(  # pyright: ignore[reportUnknownArgumentType]
                    isinstance(f[k], str) for k in AUTHOR_FACT_KEYS
                )
            ):
                p.append(f"{where}: fact keys must be {sorted(AUTHOR_FACT_KEYS)} (strings)")
                continue
            fd: dict[str, str] = f  # pyright: ignore[reportUnknownVariableType]
            fid = fd["fact_id"]
            m = FACT_ID.match(fid)
            if not m or int(m.group("turn")) != i:
                p.append(f"{where}: fact_id {fid!r} must be t{i}f<k>")
            if fid in seen_ids:
                p.append(f"{where}: duplicate fact_id {fid!r}")
            seen_ids.add(fid)
            if not fd["statement"].strip():
                p.append(f"{where}: {fid}: empty statement")
            pid = fd["passage_id"]
            if pid not in gset:
                p.append(f"{where}: {fid}: passage {pid!r} is not one of the turn's gold sources")
            elif pid in texts:
                ep = _excerpt_problem(fd["excerpt"], texts[pid])
                if ep:
                    p.append(f"{where}: {fid}: {ep}")
                also = [g for g in gl if g != pid and g in texts and fd["excerpt"] in texts[g]]
                if also:
                    p.append(
                        f"{where}: {fid}: excerpt also occurs in another gold source of the turn {also}"
                    )
            pair = (pid, fd["excerpt"])
            if ftype != "reshape" and pair in used_pairs:
                p.append(
                    f"{where}: {fid}: repeats an earlier turn's fact (only a reshape re-lists facts)"
                )
            facts[fid] = (fd["statement"], pid, fd["excerpt"])
        if ftype == "reshape" and i > 0:
            prev = {(s, pp, e) for s, pp, e in turn_facts[i - 1].values()}
            prev_pairs = {(pp, e) for _s, pp, e in prev}
            if any((pp, e) not in prev_pairs for _s, pp, e in facts.values()):
                p.append(
                    f"{where}: reshape facts must re-list the previous turn's facts (same passage + excerpt)"
                )
        if ftype != "reshape":
            used_pairs.update((pp, e) for _s, pp, e in facts.values())
        turn_facts.append(facts)
        turn_gold.append(gset)
    if seed.plan[0] != "initial":
        p.append("plan turn 0 must be initial")
    for i, ft in enumerate(seed.plan):
        if i > 0 and ft == "initial":
            p.append(f"plan turn {i}: initial only at turn 0")
        if ft == "correction" and i != 1:
            p.append(f"plan turn {i}: a correction only at turn 1")
        if ft == "topic_switch" and i != len(seed.plan) - 1:
            p.append(f"plan turn {i}: a topic switch only last")
    corr = r["corrections"]
    corr_turns = [i for i, ft in enumerate(seed.plan) if ft == "correction"]
    if not isinstance(corr, list):
        p.append("corrections must be a list")
        corr = []
    entries: list[dict[str, Any]] = [c for c in corr if isinstance(c, dict)]  # pyright: ignore[reportUnknownVariableType]
    if len(entries) != len(corr):  # pyright: ignore[reportUnknownArgumentType]
        p.append("every correction must be an object")
    if sorted(int(c.get("turn", -1)) for c in entries) != corr_turns:
        p.append(f"corrections must be exactly one per correction turn {corr_turns}")
    for c in entries:
        if frozenset(c) != AUTHOR_CORRECTION_KEYS:
            p.append(f"correction keys must be {sorted(AUTHOR_CORRECTION_KEYS)}")
            continue
        ti = c["turn"]
        if not isinstance(ti, int) or not 0 <= ti < len(turn_facts):
            continue
        if c["fact_id"] not in turn_facts[ti]:
            p.append(f"correction fact {c['fact_id']!r} is not a fact of turn {ti}")
        sup = c["supersedes"]
        earlier = {fid for tf in turn_facts[:ti] for fid in tf}
        if (
            not isinstance(sup, list)
            or not sup
            or not all(s in earlier for s in sup)  # pyright: ignore[reportUnknownVariableType]
            or len(set(sup)) != len(sup)  # pyright: ignore[reportUnknownArgumentType]
        ):
            p.append(
                f"correction supersedes must list one or more distinct facts of turns before {ti}"
            )
    return Validation("invalid" if p else "authored", p)


def to_item(seed: SeedSet, rec: Mapping[str, Any]) -> dict[str, Any]:
    """An authored (validated) record -> one pack item in the DRIVER schema (passage ids mapped to chunk ids)."""
    pid = passage_ids(seed)
    turns: list[dict[str, Any]] = []
    for t in rec["turns"]:
        focus = t["focus_gold_source"]
        turns.append(
            {
                "user_text": t["user_text"],
                "follow_up_type": t["follow_up_type"],
                "gold_sources": [pid[g] for g in t["gold_sources"]],
                "focus_gold_source": pid[focus] if focus is not None else None,
                "checklist": [
                    {"fact_id": f["fact_id"], "statement": f["statement"], "excerpt": f["excerpt"]}
                    for f in t["checklist"]
                ],
                "expect_kind": EXPECTED_KIND_OF[t["follow_up_type"]],
            }
        )
    superseded = {s for c in rec["corrections"] for s in c["supersedes"]}
    all_ids = [f["fact_id"] for t in rec["turns"] for f in t["checklist"]]
    tags: list[str] = []
    for t in rec["turns"][1:]:
        if t["follow_up_type"] not in tags:
            tags.append(t["follow_up_type"])
    return {
        "item_id": seed.seed_id,
        "language": seed.conversation_language,
        "kind_tags": tags,
        "turns": turns,
        "consolidate": {
            "checklist_union": [f for f in all_ids if f not in superseded],
            "corrections": [
                {"turn": c["turn"], "fact_id": c["fact_id"], "supersedes": c["supersedes"][0]}
                for c in rec["corrections"]
            ],
        },
    }


def item_meta(seed: SeedSet, rec: Mapping[str, Any]) -> dict[str, Any]:
    """The SIDECAR record of one item (no text): what the driver schema has no key for. ``supersedes_all`` keeps every
    id the author listed (the item's ``supersedes`` carries the first, the primary one)."""
    return {
        "item_id": seed.seed_id,
        "evidence_language": seed.evidence_language,
        "conversation_language": seed.conversation_language,
        "pclass": seed.pclass,
        "template": seed.template,
        "supersedes_all": {str(c["turn"]): list(c["supersedes"]) for c in rec["corrections"]},
    }


def validate_item(item: Any, chunk_text: Mapping[str, str]) -> list[str]:
    """Problems of one pack item: the DRIVER parser's, then the kit's content rules against the texts of the chunks
    it names; [] when sound."""
    p = driver_problems(item)
    if p:
        return p
    it: dict[str, Any] = item
    turns: Sequence[dict[str, Any]] = it["turns"]
    if turns[0]["follow_up_type"] != "initial" or any(
        t["follow_up_type"] == "initial" for t in turns[1:]
    ):
        p.append("turn 0 and only turn 0 is initial")
    earlier: set[str] = set()
    for i, t in enumerate(turns):
        where = f"turn {i}"
        if t["expect_kind"] != EXPECTED_KIND_OF[t["follow_up_type"]]:
            p.append(
                f"{where}: expect_kind {t['expect_kind']!r} != {EXPECTED_KIND_OF[t['follow_up_type']]!r}"
            )
        p.extend(
            f"{where}: {x}"
            for x in user_text_problems(t["user_text"], t["follow_up_type"], it["language"])
        )
        gold: list[str] = t["gold_sources"]
        if not gold or any(g not in chunk_text for g in gold):
            p.append(f"{where}: gold sources missing or not resolvable to a chunk text")
        focus = t["focus_gold_source"]
        if t["follow_up_type"] in FOCUS_REQUIRED and focus is None:
            p.append(f"{where}: focus_gold_source required")
        if focus is not None and (t["follow_up_type"] not in FOCUS_ALLOWED or focus not in earlier):
            p.append(
                f"{where}: focus_gold_source must be an earlier turn's gold source on a drill-down type"
            )
        for f in t["checklist"]:
            hits = [g for g in gold if g in chunk_text and chunk_text[g].count(f["excerpt"]) == 1]
            dup = [g for g in gold if g in chunk_text and chunk_text[g].count(f["excerpt"]) > 1]
            if len(hits) != 1 or dup or len(f["excerpt"].strip()) < MIN_EXCERPT_CHARS:
                p.append(
                    f"{where}: {f['fact_id']}: excerpt must occur exactly once in exactly one gold chunk"
                )
        earlier.update(gold)
    ids = fact_ids(it)
    if len(set(ids)) != len(ids):
        p.append("fact ids not unique in the item")
    union: list[str] = it["consolidate"]["checklist_union"]
    if not set(union) <= set(ids) or len(set(union)) != len(union):
        p.append("checklist_union must be distinct fact ids of the item")
    for c in it["consolidate"]["corrections"]:
        ti = c["turn"]
        if not 0 <= ti < len(turns) or turns[ti]["follow_up_type"] != "correction":
            p.append(f"correction turn {ti} is not a correction turn")
        elif c["fact_id"] not in {f["fact_id"] for f in turns[ti]["checklist"]}:
            p.append(f"correction fact {c['fact_id']!r} not in turn {ti}")
        if c["fact_id"] not in union:
            p.append(f"correction fact {c['fact_id']!r} missing from checklist_union")
        if c.get("supersedes") is None:
            p.append(
                f"correction at turn {ti} names no superseded fact (the judge needs it, review r1 F3)"
            )
        elif c["supersedes"] in union:
            p.append(f"superseded fact {c['supersedes']!r} still in checklist_union")
    n_corr_turns = sum(1 for t in turns if t["follow_up_type"] == "correction")
    if n_corr_turns != len(it["consolidate"]["corrections"]):
        p.append("one consolidate.corrections entry per correction turn")
    return p
