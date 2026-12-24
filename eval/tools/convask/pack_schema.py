"""The conversational-Ask PACK schema (lane DRIVER; agreed with lane PACK, which imports this file).

One pack = a JSONL file (one :class:`PackItem` per line) or a JSON list of items. An item is one scripted conversation
(DESIGN §11 Card A) plus the Consolidate expectations for Card B::

    {"item_id": "cv-en-0001", "language": "en", "kind_tags": ["drilldown_named", "correction"],
     "turns": [
       {"user_text": "...", "follow_up_type": "initial", "gold_sources": ["<chunk uuid>", ...],
        "focus_gold_source": null,
        "checklist": [{"fact_id": "F1", "statement": "...", "excerpt": "<verbatim passage text>"}],
        "expect_kind": "initial"},
       {"user_text": "Tell me more about {focus_n}", "follow_up_type": "drilldown_named", ...,
        "focus_gold_source": "<chunk uuid cited by an earlier turn's gold>", "expect_kind": "drilldown"}],
     "consolidate": {"checklist_union": ["F1", "F3"], "corrections": [{"turn": 2, "fact_id": "F5", "supersedes": "F2"}]}}

Rules the validator enforces (:func:`item_problems`):

* turn 0 is ``follow_up_type = initial`` with ``expect_kind = initial``; no later turn is;
* ``expect_kind`` agrees with ``follow_up_type`` (:data:`ALLOWED_EXPECT`);
* a pack item NEVER names a run-time number (R1-F5): a ``drilldown_named`` turn carries the placeholder
  :data:`FOCUS_PLACEHOLDER` exactly once and names its ``focus_gold_source`` (a chunk id that is a gold source of an
  EARLIER turn); the driver substitutes the live ``[n]`` at run time, or marks the item not-applicable. No other turn
  carries the placeholder or any literal ``[n]`` marker;
* ``focus_gold_source`` is allowed only on ``drilldown`` / ``drilldown_named`` turns;
* gold sources are chunk UUIDs; only a ``reshape`` turn may have none (it retrieves nothing);
* fact ids are unique across the item; every fact has a non-empty statement and excerpt;
* ``consolidate.checklist_union`` names existing facts; each correction names a turn whose ``follow_up_type`` is
  ``correction`` and a fact of THAT turn's checklist, and ``supersedes`` (optional) a fact of an EARLIER turn;
  ``supersedes_all`` (optional, canfix R-141-13 / review r1 minor) lists EVERY superseded fact, each of an earlier turn.

The pack's SIDECAR meta (``<stem>.meta.jsonl`` next to it, kit ``pack.assemble.write_meta``) carries the author's full
``supersedes_all`` per correction turn; :func:`load_pack` attaches it to the corrections (the pack file is unchanged and
its sha stays the freeze's), so the judge's consolidate view shows every superseded fact, not only the first.

Pure: no DB, no model, no network. Excerpts (and statements) are corpus text, so a pack ALWAYS lives under
``local-only/`` — frozen or not; a freeze pins its sha256 (the driver's ``run.json`` records ``pack_sha256``) and the
card cites that sha, never the pack's content.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from km.common.jsonl import jsonl_lines

SCHEMA_VERSION = "convask-pack-v1"

#: The pack languages (R-114-5 P1 order).
LANGUAGES: tuple[str, ...] = ("en", "ru", "zh", "es")

FollowUpType = Literal[
    "initial",
    "clarification",
    "drilldown",
    "drilldown_named",
    "new_aspect",
    "reshape",
    "correction",
    "topic_switch",
]
FOLLOW_UP_TYPES: tuple[str, ...] = (
    "initial",
    "clarification",
    "drilldown",
    "drilldown_named",
    "new_aspect",
    "reshape",
    "correction",
    "topic_switch",
)

#: What the interpreter should read (DESIGN §6.2 kinds; ``initial`` is turn 0).
ExpectKind = Literal["initial", "drilldown", "new_aspect", "reshape"]
EXPECT_KINDS: tuple[str, ...] = ("initial", "drilldown", "new_aspect", "reshape")

#: follow_up_type -> the expect_kind values it may carry (DESIGN §6.2: corrections and topic switches are new_aspect;
#: a clarification is about something the conversation said (drilldown) or a new facet of it (new_aspect)).
ALLOWED_EXPECT: dict[str, frozenset[str]] = {
    "initial": frozenset({"initial"}),
    "clarification": frozenset({"drilldown", "new_aspect"}),
    "drilldown": frozenset({"drilldown"}),
    "drilldown_named": frozenset({"drilldown"}),
    "new_aspect": frozenset({"new_aspect"}),
    "reshape": frozenset({"reshape"}),
    "correction": frozenset({"new_aspect"}),
    "topic_switch": frozenset({"new_aspect"}),
}

#: The run-time number placeholder of a ``drilldown_named`` turn: the driver replaces it with ``[n]``, the live
#: global number of the turn's ``focus_gold_source`` in the conversation (R1-F5).
FOCUS_PLACEHOLDER = "{focus_n}"

#: Turns per conversation (plan §5: "3-4 scripted turns"). Shape, not value: tests read these constants.
MIN_TURNS = 3
MAX_TURNS = 4

_LITERAL_CITE = re.compile(r"\[\d+\]")
_ITEM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_FACT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChecklistFact(_M):
    fact_id: str
    #: the fact, stated in the item's language
    statement: str
    #: the passage text the fact was written from, copied character for character
    excerpt: str


class Turn(_M):
    user_text: str
    follow_up_type: FollowUpType
    gold_sources: list[str] = Field(default_factory=list)
    focus_gold_source: str | None = None
    checklist: list[ChecklistFact] = Field(default_factory=list)
    expect_kind: ExpectKind


class Correction(_M):
    #: the index of the correcting turn (its follow_up_type is ``correction``)
    turn: int
    #: the fact (in that turn's checklist) stating the CORRECTED content
    fact_id: str
    #: optional: the earlier fact the correction overrides (the PRIMARY one, the author's first)
    supersedes: str | None = None
    #: optional: EVERY earlier fact the correction overrides (the pack meta's ``supersedes_all``; empty = unknown)
    supersedes_all: list[str] = Field(default_factory=list)


class Consolidate(_M):
    checklist_union: list[str]
    corrections: list[Correction] = Field(default_factory=list)


class PackItem(_M):
    item_id: str
    language: str
    kind_tags: list[str] = Field(default_factory=list)
    turns: list[Turn]
    consolidate: Consolidate | None = None

    def fact(self, fact_id: str) -> ChecklistFact | None:
        for t in self.turns:
            for f in t.checklist:
                if f.fact_id == fact_id:
                    return f
        return None

    def fact_turn(self, fact_id: str) -> int | None:
        for i, t in enumerate(self.turns):
            if any(f.fact_id == fact_id for f in t.checklist):
                return i
        return None


def _is_uuid(s: str) -> bool:
    try:
        uuid.UUID(str(s))
    except ValueError:
        return False
    return True


def item_problems(item: PackItem) -> list[str]:
    """Every rule of the module doc the item breaks (empty = valid). Messages carry ids and indices only."""
    p: list[str] = []
    iid = item.item_id
    if not _ITEM_ID.match(iid):
        p.append(f"{iid}: item_id shape")
    if item.language not in LANGUAGES:
        p.append(f"{iid}: language {item.language!r} not in {LANGUAGES}")
    if not MIN_TURNS <= len(item.turns) <= MAX_TURNS:
        p.append(f"{iid}: {len(item.turns)} turns, want {MIN_TURNS}..{MAX_TURNS}")
    bad_tags = [t for t in item.kind_tags if t not in FOLLOW_UP_TYPES]
    if bad_tags:
        p.append(f"{iid}: unknown kind_tags {bad_tags}")
    seen_facts: Counter[str] = Counter()
    for i, t in enumerate(item.turns):
        where = f"{iid} turn {i}"
        if not t.user_text.strip():
            p.append(f"{where}: empty user_text")
        if (i == 0) != (t.follow_up_type == "initial"):
            p.append(
                f"{where}: follow_up_type {t.follow_up_type} (turn 0 and only turn 0 is initial)"
            )
        if t.expect_kind not in ALLOWED_EXPECT[t.follow_up_type]:
            p.append(f"{where}: expect_kind {t.expect_kind} not allowed for {t.follow_up_type}")
        if _LITERAL_CITE.search(t.user_text):
            p.append(
                f"{where}: user_text names a literal [n] (pack items never name a run-time number)"
            )
        n_ph = t.user_text.count(FOCUS_PLACEHOLDER)
        if t.follow_up_type == "drilldown_named":
            if n_ph != 1:
                p.append(
                    f"{where}: drilldown_named needs {FOCUS_PLACEHOLDER} exactly once (has {n_ph})"
                )
            if t.focus_gold_source is None:
                p.append(f"{where}: drilldown_named needs a focus_gold_source")
        elif n_ph:
            p.append(f"{where}: {FOCUS_PLACEHOLDER} only on drilldown_named")
        if t.focus_gold_source is not None:
            if t.follow_up_type not in ("drilldown", "drilldown_named"):
                p.append(f"{where}: focus_gold_source only on drilldown / drilldown_named")
            earlier = {s for e in item.turns[:i] for s in e.gold_sources}
            if t.focus_gold_source not in earlier:
                p.append(f"{where}: focus_gold_source is not a gold source of an earlier turn")
        if not t.gold_sources and t.follow_up_type != "reshape":
            p.append(f"{where}: no gold_sources (only a reshape may have none)")
        bad = [s for s in t.gold_sources if not _is_uuid(s)]
        if bad:
            p.append(f"{where}: {len(bad)} gold_sources are not chunk uuids")
        if len(set(t.gold_sources)) != len(t.gold_sources):
            p.append(f"{where}: duplicate gold_sources")
        if not t.checklist:
            p.append(f"{where}: empty checklist")
        for f in t.checklist:
            seen_facts[f.fact_id] += 1
            if not _FACT_ID.match(f.fact_id):
                p.append(f"{where}: fact_id shape {f.fact_id!r}")
            if not f.statement.strip() or not f.excerpt.strip():
                p.append(f"{where}: fact {f.fact_id} has an empty statement or excerpt")
    dup = sorted(k for k, n in seen_facts.items() if n > 1)
    if dup:
        p.append(f"{iid}: duplicate fact_ids {dup}")
    c = item.consolidate
    if c is not None:
        missing = [f for f in c.checklist_union if item.fact(f) is None]
        if missing:
            p.append(f"{iid}: consolidate.checklist_union names unknown facts {missing}")
        if not c.checklist_union:
            p.append(f"{iid}: empty consolidate.checklist_union")
        for k, corr in enumerate(c.corrections):
            where = f"{iid} correction {k}"
            if not 0 < corr.turn < len(item.turns):
                p.append(f"{where}: turn {corr.turn} out of range")
                continue
            if item.turns[corr.turn].follow_up_type != "correction":
                p.append(f"{where}: turn {corr.turn} is not a correction turn")
            if item.fact_turn(corr.fact_id) != corr.turn:
                p.append(f"{where}: fact {corr.fact_id} is not in turn {corr.turn}'s checklist")
            if corr.supersedes is not None:
                st = item.fact_turn(corr.supersedes)
                if st is None or st >= corr.turn:
                    p.append(
                        f"{where}: supersedes {corr.supersedes} is not a fact of an earlier turn"
                    )
            for sid in corr.supersedes_all:
                st = item.fact_turn(sid)
                if st is None or st >= corr.turn:
                    p.append(f"{where}: supersedes_all {sid} is not a fact of an earlier turn")
    return p


class PackError(ValueError):
    """The pack does not parse or does not validate; ``problems`` lists every finding (ids only)."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__(f"{len(self.problems)} pack problem(s): " + "; ".join(self.problems[:5]))


def parse_items(rows: Iterable[Mapping[str, Any]]) -> list[PackItem]:
    """Parse + validate every row; raises :class:`PackError` with ALL problems (never only the first)."""
    items: list[PackItem] = []
    problems: list[str] = []
    for k, row in enumerate(rows):
        try:
            items.append(PackItem.model_validate(dict(row)))
        except ValidationError as e:
            locs = "; ".join(
                f"{'.'.join(str(x) for x in err['loc'])}: {err['type']}" for err in e.errors()[:5]
            )
            problems.append(f"row {k}: {locs}")
    ids = Counter(i.item_id for i in items)
    problems.extend(f"duplicate item_id {i}" for i, n in sorted(ids.items()) if n > 1)
    for it in items:
        problems.extend(item_problems(it))
    if problems:
        raise PackError(problems)
    return items


def read_rows(path: Path) -> list[dict[str, Any]]:
    raw = path.read_text(encoding="utf-8")
    s = raw.lstrip()
    if s.startswith("["):
        data = json.loads(raw)
        if not isinstance(data, list):
            raise PackError(["a JSON pack must be a list of items"])
        return data
    return [json.loads(line) for line in jsonl_lines(raw) if line.strip()]  # "\n" only (OI-740)


def meta_path(path: str | Path) -> Path:
    """The pack's sidecar meta path (kit ``pack.assemble.meta_path``: ``<stem>.meta.jsonl`` next to the pack)."""
    p = Path(path)
    return p.with_name(p.stem + ".meta.jsonl")


def attach_meta(
    rows: Sequence[Mapping[str, Any]], meta: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The pack rows with each correction's ``supersedes_all`` from the sidecar meta rows (keyed by item id and the
    correction's turn). Rows the meta does not name are returned unchanged; nothing else is read from the meta."""
    sup: dict[str, Mapping[str, Any]] = {
        str(m["item_id"]): m.get("supersedes_all") or {} for m in meta if m.get("item_id")
    }
    out: list[dict[str, Any]] = []
    for row in rows:
        r = dict(row)
        cons = r.get("consolidate")
        by_turn = sup.get(str(r.get("item_id")))
        if isinstance(cons, Mapping) and by_turn:
            corrs = []
            for c in cons.get("corrections") or ():
                c = dict(c)
                ids = by_turn.get(str(c.get("turn")))
                if ids:
                    c["supersedes_all"] = [str(x) for x in ids]
                corrs.append(c)
            r["consolidate"] = {**dict(cons), "corrections": corrs}
        out.append(r)
    return out


def load_pack(path: str | Path, meta: str | Path | None = None) -> list[PackItem]:
    """Parse + validate the pack; the sidecar meta (``meta``, default :func:`meta_path` when that file exists) adds
    each correction's ``supersedes_all``. ``meta`` names a sidecar explicitly (e.g. the full pack's meta for a canary
    subset pack, whose own sidecar does not exist)."""
    rows = read_rows(Path(path))
    mp = Path(meta) if meta is not None else meta_path(path)
    if meta is not None or mp.exists():
        rows = attach_meta(rows, read_rows(mp))
    return parse_items(rows)


def pack_sha(path: str | Path) -> str:
    """sha256 of the pack file's bytes (the manifest key)."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def composition(items: Sequence[PackItem]) -> dict[str, Any]:
    """The pack composition by turn kind — the cost formula's input (plan §5 GO packet): turns per ``expect_kind``,
    per ``follow_up_type``, per language, consolidations, checklist facts per kind and follow-up count."""
    by_kind: Counter[str] = Counter()
    by_type: Counter[str] = Counter()
    facts_by_kind: Counter[str] = Counter()
    by_lang: Counter[str] = Counter()
    for it in items:
        by_lang[it.language] += 1
        for t in it.turns:
            by_kind[t.expect_kind] += 1
            by_type[t.follow_up_type] += 1
            facts_by_kind[t.expect_kind] += len(t.checklist)
    consolidations = sum(1 for it in items if it.consolidate is not None)
    return {
        "schema": SCHEMA_VERSION,
        "items": len(items),
        "turns": sum(by_kind.values()),
        "follow_up_turns": sum(by_kind.values()) - by_kind.get("initial", 0),
        "by_expect_kind": dict(sorted(by_kind.items())),
        "by_follow_up_type": dict(sorted(by_type.items())),
        "facts_by_expect_kind": dict(sorted(facts_by_kind.items())),
        "by_language": dict(sorted(by_lang.items())),
        "consolidations": consolidations,
        "consolidate_union_facts": sum(
            len(it.consolidate.checklist_union) for it in items if it.consolidate
        ),
        "corrections": sum(len(it.consolidate.corrections) for it in items if it.consolidate),
        "consolidations_with_corrections": sum(
            1 for it in items if it.consolidate and it.consolidate.corrections
        ),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m convask.pack_schema PACK`` -> validates and prints the composition (counts only)."""
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pack", type=Path)
    a = ap.parse_args(argv)
    try:
        items = load_pack(a.pack)
    except PackError as e:
        print(json.dumps({"ok": False, "problems": e.problems}, indent=1))
        return 1
    print(
        json.dumps(
            {"ok": True, "sha256": pack_sha(a.pack), **composition(items)}, indent=1, sort_keys=True
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
