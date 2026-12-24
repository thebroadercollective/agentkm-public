"""km-generate SECONDARY reliability tasks (DESIGN §5.2 "Secondary reliability tasks"; plan Rev 2 §6 L4g,
§13 NEW-m3). Run inside the generate worker, per item, for the tasks ``GenerateItem.secondary`` lists. Never
in the headline; scored deterministically by ``kmeval.scoring.generate``.

Each task calls production's own DB-free LLM building block, with the item's per-item client (so every call
is captured and classified by the runner):

* ``keywords`` / ``translate``: ``km.retrieval.keyword_llm.draw_keywords`` (the keywords-v2 call, then the
  keywords-translate-v1 call when ``translate`` is listed), over a ``KeywordPlan`` resolved from the run's
  toml exactly as ``hybrid.run_point_path`` resolves it (``resolve_keyword_plan``), with ``llm_translate``
  set by the item's task list. Production's wall-clock budget (``keyword_llm_budget_ms``) is widened to
  :data:`KEYWORD_BUDGET_S` — latency is a non-goal (requirement 14), so a slow candidate is not a format
  failure. The client is production's ``_no_retry_client`` copy, as ``KeywordLLMJob`` uses.
* ``router``: ``km.retrieval.router._classify(llm, toml, nq)`` — the LLM fallback building block.
  ``route()`` needs a DB connection and embeddings before it reaches it (deviation D10, plan §13 NEW-m3).
* ``map``: ``km.retrieval.tier3._map_one`` over the item's blocks: ONE map call on the first
  ``tier3_map_batch_passages`` blocks in pack order (the remainder planner needs a rerank pool, which a
  frozen context does not have), the message rendered by production's ``render_map_message`` with the map
  role's registry-resolved prompt; the reply is also parsed by production's ``parse_map_notes``.

* ``title``: ``km.conversation.title.generate_title``, the one short call the route starts beside the first
  turn of every new conversation (R-141-26). Listed for every item, because production sends it with every
  first question.

A task that raises is recorded by exception TYPE name (never its text) and never fails the item.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from kmeval.packs import GenerateItem
from kmeval.suites.base import jsonable

#: The keyword draw's read budget in kmeval (production: ``keyword_llm_budget_ms``, a latency bound).
KEYWORD_BUDGET_S = 600.0
TASKS = ("keywords", "translate", "router", "map", "title")


def _toml(cfg: Any) -> dict[str, Any]:
    return cfg.toml if hasattr(cfg, "toml") else cfg


def _keywords(item: GenerateItem, llm: Any, cfg: Any, nq: str, tasks: list[str]) -> dict[str, Any]:
    from km.retrieval import keyword_llm
    from km.retrieval.keyword_langs import resolve_keyword_plan

    toml = _toml(cfg)
    plan = replace(resolve_keyword_plan(toml), llm_translate="translate" in tasks)
    budget_s = max(plan.llm_budget_ms / 1000.0, KEYWORD_BUDGET_S)
    draw = keyword_llm.draw_keywords(
        keyword_llm._no_retry_client(llm),  # noqa: SLF001 — production's own client copy
        toml,
        nq,
        item.question_language,
        plan,
        budget_s,
    )
    out: dict[str, Any] = {}
    if "keywords" in tasks:
        out["keywords"] = {
            "keywords": list(draw.keywords),
            "truncated_from": draw.truncated_from,
            "failure": draw.failure,
            "prompt": jsonable(draw.prompt),
            "budget_s": budget_s,
        }
    if "translate" in tasks:
        ran = draw.translate_prompt is not None
        out["translate"] = {
            "ran": ran,
            "keywords": list(draw.keywords),
            "targets": list(draw.targets),
            "translations": (
                {str(k): dict(v) for k, v in sorted(draw.translations.items())}
                if draw.translations is not None
                else None
            ),
            "failure": draw.translate_failure,
            "keywords_failure": draw.failure,
            "prompt": jsonable(draw.translate_prompt),
        }
    return out


def _router(llm: Any, cfg: Any, nq: str) -> dict[str, Any]:
    from km.retrieval import router

    try:
        verdict = router._classify(llm, _toml(cfg), nq)  # noqa: SLF001 — D10
    except Exception as exc:  # noqa: BLE001 — recorded, never fails the item
        return {"verdict": None, "failure": type(exc).__name__, "deviation": "D10"}
    return {"verdict": verdict, "failure": None, "deviation": "D10"}


def _map(item: GenerateItem, llm: Any, cfg: Any, nq: str) -> dict[str, Any]:
    from km.retrieval import tier3
    from km.retrieval.composer import resolved_prompt_for

    from kmeval.suites.generate.run import build_blocks

    lv = tier3.tier3_levers(_toml(cfg))
    batch = int(lv.get("tier3_map_batch_passages", tier3.DEFAULT_BATCH_PASSAGES))
    max_tokens = int(lv.get("tier3_map_max_tokens", tier3.DEFAULT_MAP_MAX_TOKENS))
    blocks = build_blocks(item)[:batch]
    prompt = resolved_prompt_for(cfg, tier3.ROLE_MAP)
    message = tier3.render_map_message(nq, item.question_language, blocks)
    rec: dict[str, Any] = {"n_passages": len(blocks), "prompt": jsonable(prompt.as_stamp())}
    try:
        reply = tier3._map_one(llm, cfg, prompt.text, message, max_tokens)  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001 — recorded, never fails the item
        rec.update(reply=None, failure=type(exc).__name__)
        return rec
    notes, dropped = tier3.parse_map_notes(reply, n_passages=len(blocks))
    rec.update(reply=reply, failure=None, notes_kept=len(notes), notes_dropped=dropped)
    return rec


def _title(item: GenerateItem, llm: Any, cfg: Any) -> dict[str, Any]:
    from km.conversation.title import generate_title
    from km.conversation.turn import _detect

    try:
        title = generate_title(llm, cfg, question=item.question, language=_detect(item.question))
    except Exception as exc:  # noqa: BLE001 — recorded, never fails the item (production keeps the default title)
        return {"title": None, "failure": type(exc).__name__}
    return {"title": title, "failure": None}


def run_secondary(item: GenerateItem, llm: Any, cfg: Any) -> dict[str, Any]:
    """``{task: record}`` for every task in ``item.secondary`` (empty dict when none)."""
    from km.retrieval.qlang import normalize_query

    tasks = [t for t in TASKS if t in item.secondary]
    if not tasks:
        return {}
    nq = normalize_query(item.question)
    out: dict[str, Any] = {}
    if "keywords" in tasks or "translate" in tasks:
        try:
            out.update(_keywords(item, llm, cfg, nq, tasks))
        except Exception as exc:  # noqa: BLE001 — a config/plan fault: recorded per task
            for t in ("keywords", "translate"):
                if t in tasks:
                    out[t] = {"failure": f"setup:{type(exc).__name__}"}
    if "router" in tasks:
        out["router"] = _router(llm, cfg, nq)
    if "title" in tasks:
        out["title"] = _title(item, llm, cfg)
    if "map" in tasks:
        try:
            out["map"] = _map(item, llm, cfg, nq)
        except Exception as exc:  # noqa: BLE001
            out["map"] = {"reply": None, "failure": f"setup:{type(exc).__name__}"}
    return out
