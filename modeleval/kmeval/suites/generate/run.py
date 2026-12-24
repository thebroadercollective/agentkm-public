"""km-generate run_item: the first turn of a conversation on one frozen context (DESIGN §5.2; OI-1165).

The answer is written by production's conversation turn (:mod:`kmeval.suites.generate.frozen_turn`): its
prompts (roles ``conv_point`` / ``conv``), its message, its budget, the streamed draft, its post-checks and
the one regeneration. Blocks become production ``CiteBlock``s in pack order; an item with pages is a
synthesis turn and gets a real ``SynthContext`` (no clusters, no tensions, no scaffold pages, no claim rows),
any other a point turn (D-ctx).

``cites`` is the numbering of the delivered sources (``[n]`` -> kind and id) as production fixed it; the
scorer resolves every marker with it.
"""

from __future__ import annotations

import uuid
from typing import Any

from kmeval.packs import GenerateItem
from kmeval.suites.base import SuiteContext, jsonable


def build_blocks(item: GenerateItem) -> list[Any]:
    from km.retrieval.composer import CiteBlock

    return [
        CiteBlock(
            cite_id=i,
            chunk_id=uuid.UUID(b.chunk_id),
            doc_id=uuid.UUID(b.doc_id),
            text=b.text,
            doc_title=b.doc_title,
            source_type=b.source_type,
            language=b.language,
            page=b.page if b.visual else None,
            char_start=b.char_start,
            char_end=b.char_end,
            visual=b.visual,
        )
        for i, b in enumerate(item.blocks, start=1)
    ]


def build_synth(item: GenerateItem) -> Any:
    from km.retrieval.types import PageRef, SynthContext

    pages = tuple(
        PageRef(
            page_id=uuid.UUID(p.page_id),
            kind=p.kind,
            title=p.title,
            markdown=p.markdown,
            rev=1,
            entity_id=None,
            topic_slug=None,
        )
        for p in item.pages
    )
    return SynthContext(
        pages=pages, clusters=(), tensions=(), scaffold_topic_pages=(), scaffold_advisory=False
    )


def path_for(item: GenerateItem) -> str:
    return "synthesis" if item.family == "synthesis" or item.pages else "point"


def run_item(item: GenerateItem, ctx: SuiteContext) -> dict[str, Any]:
    from kmeval.suites.generate.frozen_turn import run_first_turn

    path = path_for(item)
    synth = build_synth(item) if path == "synthesis" else None
    got = run_first_turn(item, build_blocks(item), synth, ctx.llm, ctx.cfg)
    pc = got["post_check"]
    delivered = got["delivered"]
    out: dict[str, Any] = {
        "suite": "generate",
        "item_id": item.item_id,
        "path": path,
        "turn_kind": got["kind"],
        "markdown": got["markdown"],
        "status": got["status"],
        "post_check": jsonable(pc),
        "tensions_rendered": jsonable(got["tensions_rendered"]),
        "composer_version": got["composer_version"],
        "prompts": [jsonable(pc["prompt"])] if pc.get("prompt") else [],
        "answer_language": got["answer_language"],
        "budget": jsonable(got["record"].get("budget")),
        "cites": [{"n": b.cite_id, "kind": b.kind, "id": str(b.ref_id)} for b in delivered],
    }
    if item.secondary:
        from kmeval.suites.generate.secondary import run_secondary

        out["secondary"] = run_secondary(item, ctx.llm, ctx.cfg)
    return out
