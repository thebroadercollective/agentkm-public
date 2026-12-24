"""The convask judge adapter (plan §5 "Lane DRIVER" row 2; DESIGN §11).

The judge is the km-verify gateway alias through kmeval's OWN judge client (``modeleval/kmeval/judge/client.py``:
no sampling parameter unless one is stated, LiteLLM cache busted, strict JSON validated against a pydantic schema, the
stop reason read before the text, at most one second turn, identity read from the gateway's ``/model/info`` and re-read
after the batch). Two NEW rubric files are the instruments, each
sha-stamped (a changed file is a new instrument):

* ``rubrics/followup_v1.md`` — task ``answer`` (every Card-A turn of every arm: checklist / statements / abstention
  + ``context``) and task ``interpretation`` (conv-arm follow-ups: the interpreter's kind and standalone rewrite);
* ``rubrics/consolidate_v2.md`` — Card B (the consolidated turn of the conv arm and of each derived arm); v1 is the
  canary's instrument, kept as a record.

Every view is BLIND: no arm, repeat, trace id or system name; the cited view holds only the blocks the answer cites,
keyed by the answer's own numbers (kmeval generate's ``build_view`` shape, statements from the same production
splitter on the same canonical rendering). The judge's request ``item_id`` carries the unit coordinates without the
arm, so two arms that produced the SAME view share one cached verdict (the cache key also hashes the view).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from convask.pack_schema import PackItem

RUBRIC_DIR = Path(__file__).resolve().parent / "rubrics"
FOLLOWUP_RUBRIC = RUBRIC_DIR / "followup_v1.md"
#: v2 (canfix, R-141-13 §3.3 corrections / R-141-15 §3.1 duplicates); ``consolidate_v1.md`` stays on disk as the
#: record of the instrument the canary was judged under (a changed file is a new instrument).
CONSOLIDATE_RUBRIC = RUBRIC_DIR / "consolidate_v2.md"
#: The judge's VISIBLE answer; kmeval's judge client adds the thinking allowance on top.
JUDGE_MAX_TOKENS = 4096
MODELEVAL = Path(__file__).resolve().parents[3] / "modeleval"


@cache
def kmeval(name: str) -> Any:
    """Import a kmeval module (``modeleval/`` is its own tool tree, run on km's locked venv; not on km's path)."""
    if str(MODELEVAL) not in sys.path:
        sys.path.insert(0, str(MODELEVAL))
    return importlib.import_module(name)


def rubric_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rubric_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------ verdict schemas


class _J(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


ChecklistLabelT = Literal["covered", "partial", "contradicted", "absent"]
StatementLabelT = Literal["supported", "unsupported", "contradicted"]
AbstentionT = Literal["answered", "abstained-clean", "abstained-with-fabrication"]
ContextT = Literal["not-applicable", "follows-conversation", "isolation-failure"]


class ChecklistLabel(_J):
    id: str
    label: ChecklistLabelT


class StatementLabel(_J):
    id: str
    label: StatementLabelT


class AnswerVerdict(_J):
    checklist: list[ChecklistLabel]
    statements: list[StatementLabel]
    abstention: AbstentionT
    context: ContextT


class InterpretationVerdict(_J):
    kind: Literal["correct", "incorrect"]
    standalone: Literal["adequate", "inadequate"]


class ConsolidateFact(_J):
    id: str
    label: ChecklistLabelT
    repeated: bool


class CorrectionLabel(_J):
    id: str
    label: Literal["honoured", "ignored", "absent"]


class ConsolidateVerdict(_J):
    checklist: list[ConsolidateFact]
    statements: list[StatementLabel]
    corrections: list[CorrectionLabel]
    abstention: AbstentionT
    organisation: Literal["by-topic", "by-turn", "mixed"]


def verdict_id_error(verdict: BaseModel, view: Mapping[str, Any]) -> str | None:
    """None when the verdict labels exactly the view's ids (each once) for every list the view carries."""
    for key in ("checklist", "statements", "corrections"):
        if key not in view:
            continue
        want = [x["id"] for x in view[key]]
        got = [x.id for x in getattr(verdict, key)]
        if len(got) != len(set(got)):
            return f"duplicate {key} ids"
        if set(got) != set(want):
            return f"{key} ids differ from the view"
    return None


# ------------------------------------------------------------------------------------------------ views


def canonical_markdown(md: str) -> str:
    return kmeval("kmeval.scoring.generate").canonical_markdown(md)


def statements(md: str) -> list[Any]:
    return kmeval("kmeval.scoring.generate").statements(md)


def _cited(md: str) -> list[int]:
    from km.retrieval.post_checks import cited_ids

    return sorted(cited_ids(md))


def _sources(
    md: str, blocks: Sequence[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[int]]:
    by = {int(b["n"]): b for b in blocks}
    cited = _cited(md)
    srcs = [
        {
            "cite": n,
            "kind": by[n].get("kind") or "chunk",
            "title": by[n].get("title") or "",
            "text": by[n].get("text") or "",
        }
        for n in cited
        if n in by
    ]
    return srcs, [n for n in cited if n not in by]


def _statements(md: str) -> list[dict[str, Any]]:
    return [
        {"id": f"S{i}", "text": s.text, "cites": list(s.cites)}
        for i, s in enumerate(statements(md), 1)
    ]


#: The view instrument (lane READING r1): marker spacing normalised and cited sources renumbered 1..k by first
#: appearance before the view is built (:func:`view_text`); a changed view is a new instrument (judge cache keys hash
#: the view, so a renumbered view never reuses a verdict of the old one).
VIEW_VERSION = "convask-view-v2-renumbered"
_SPACED_CITE = re.compile(r"\[[ \t]*(\d+)[ \t]*\]")
#: a single-bracket marker, never the ``[[n]]`` dialect (production's cited_ids masks it)
_MARKER = re.compile(r"(?<!\[)\[(\d+)\](?!\])")


def view_text(md: str, blocks: Sequence[Mapping[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """The judge's rendering-invariant text of one answer: ``[ n ]`` -> ``[n]``, :func:`canonical_markdown`, then every
    cited number renumbered by FIRST APPEARANCE: the resolved ones (a block carries the number) to 1..k, the
    unresolved ones after k (still listed in the view's ``unresolved``); the markers are rewritten and the blocks
    re-keyed in the same order (uncited blocks dropped: the view shows only cited sources). Conversation-global
    numbers therefore never tell the judge the arm (Card A C1 / review r1 F5)."""
    text = canonical_markdown(_SPACED_CITE.sub(r"[\1]", md or ""))
    by = {int(b["n"]): b for b in blocks}
    cited = set(_cited(text))
    order: list[int] = []
    for m in _MARKER.finditer(text):
        n = int(m.group(1))
        if n in cited and n not in order:
            order.append(n)
    resolved = [n for n in order if n in by]
    new = {n: i for i, n in enumerate(resolved + [n for n in order if n not in by], 1)}
    out = _MARKER.sub(
        lambda m: f"[{new[int(m.group(1))]}]" if int(m.group(1)) in new else m.group(0), text
    )
    return out, [{**dict(by[n]), "n": new[n]} for n in resolved]


def answer_view(
    item: PackItem, turn: int, text_row: Mapping[str, Any], earlier_user_texts: Sequence[str]
) -> dict[str, Any]:
    """Task ``answer``: the blind cited view of one turn's answer (any arm), on :func:`view_text`."""
    md, blocks = view_text(str(text_row.get("markdown") or ""), text_row.get("blocks") or ())
    srcs, unresolved = _sources(md, blocks)
    t = item.turns[turn]
    return {
        "task": "answer",
        "conversation": [{"turn": k, "user": u} for k, u in enumerate(earlier_user_texts)],
        "question": str(text_row.get("user_text") or ""),
        "question_language": item.language,
        "target_language": item.language,
        "checklist": [
            {"id": f.fact_id, "fact": f.statement, "evidence": f.excerpt} for f in t.checklist
        ],
        "sources": srcs,
        "unresolved": unresolved,
        "answer": md,
        "statements": _statements(md),
    }


def interpretation_view(
    earlier: Sequence[Mapping[str, Any]], question: str, reading: Mapping[str, Any]
) -> dict[str, Any]:
    """Task ``interpretation``: ``earlier`` = [{user, standalone_query}] of the earlier turns (conv arm)."""
    return {
        "task": "interpretation",
        "conversation": [
            {"turn": k, "user": e.get("user") or "", "standalone_query": e.get("standalone_query")}
            for k, e in enumerate(earlier)
        ],
        "question": question,
        "reading": {
            "kind": reading.get("kind"),
            "standalone_query": reading.get("standalone_query") or "",
            "correction": bool(reading.get("correction")),
        },
    }


def _statement_key(statement: str) -> str:
    return " ".join(statement.split()).casefold()


def union_facts(item: PackItem) -> list[Any]:
    """The Card B checklist: ``consolidate.checklist_union`` in order, DEDUPED BY STATEMENT at scoring time (canary
    review r1 finding 4: a reshape turn's checklist that copies an earlier turn's would count the same fact twice for
    B1 and B2-dup); the first fact of each whitespace / case-normalised statement is kept. The frozen pack is
    unchanged."""
    assert item.consolidate is not None
    seen: set[str] = set()
    out: list[Any] = []
    for fid in item.consolidate.checklist_union:
        f = item.fact(fid)
        if f is None:
            continue
        key = _statement_key(f.statement)
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out


def consolidate_view(
    item: PackItem, text_row: Mapping[str, Any], user_texts: Sequence[str]
) -> dict[str, Any]:
    """Card B: the blind cited view of one consolidated document (conv arm or a derived arm)."""
    assert item.consolidate is not None
    md, blocks = view_text(str(text_row.get("markdown") or ""), text_row.get("blocks") or ())
    srcs, unresolved = _sources(md, blocks)
    facts = union_facts(item)
    corrections = []
    for k, c in enumerate(item.consolidate.corrections, 1):
        fact = item.fact(c.fact_id)
        # every superseded fact (the pack meta's supersedes_all when loaded, else the primary one; review r1 minor)
        sup_ids = list(c.supersedes_all) or ([c.supersedes] if c.supersedes else [])
        sups = [f.statement for f in (item.fact(x) for x in sup_ids) if f is not None]
        corrections.append(
            {
                "id": f"C{k}",
                "turn": c.turn,
                "user": user_texts[c.turn] if c.turn < len(user_texts) else "",
                "fact": fact.statement if fact else "",
                "supersedes": sups,
            }
        )
    return {
        "conversation": [{"turn": k, "user": u} for k, u in enumerate(user_texts)],
        "target_language": item.language,
        "checklist": [{"id": f.fact_id, "fact": f.statement, "evidence": f.excerpt} for f in facts],
        "corrections": corrections,
        "sources": srcs,
        "unresolved": unresolved,
        "answer": md,
        "statements": _statements(md),
    }


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def request(unit: str, view: Mapping[str, Any], rubric: Path, *, bypass_cache: bool = False) -> Any:
    """A kmeval ``JudgeRequest`` for one view under one rubric (prompt sha = the rubric's sha)."""
    client = kmeval("kmeval.judge.client")
    return client.JudgeRequest(
        item_id=unit,
        prompt_sha=rubric_sha(rubric),
        messages=[
            {"role": "system", "content": rubric_text(rubric)},
            {"role": "user", "content": canonical_json(view)},
        ],
        candidate_output=dict(view),
        max_tokens=JUDGE_MAX_TOKENS,
        bypass_cache=bypass_cache,
    )


def schema_for(task: str) -> type[BaseModel]:
    return {
        "answer": AnswerVerdict,
        "interpretation": InterpretationVerdict,
        "consolidate": ConsolidateVerdict,
    }[task]


def judge_from_env(scope: str) -> Any:  # pragma: no cover - live
    """kmeval's wiring convention (``KMEVAL_JUDGE_BASE_URL`` = the LiteLLM gateway, ``KMEVAL_JUDGE_ALIAS`` default
    km-verify, ``KMEVAL_DB`` = the judge cache, ``KMEVAL_JUDGE_CACHE_SALT`` for a fresh-judgement repeat; a non-Claude
    judge also takes ``KMEVAL_JUDGE_TEMPERATURE`` and ``KMEVAL_JUDGE_THINKING_TOKENS``)."""
    return kmeval("kmeval.judge.client").judge_from_env(scope=scope)
