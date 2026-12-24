"""A frozen :class:`km.graph.link.packs.LinkPack` (OI-1361): what the graph link stage shows the model of one
pair.

Production builds it from store rows (``packs.build_pack``); ``packbuilder.build_link`` runs that function on
a test database and stores the result as plain JSON here. Rendering, the computed features, the floors and
the prompts stay production's: they run on the thawed object. The pack is the ONE input of the suite the
pinned km does not render at run time, so each pair carries the ``version`` (and the link rules) it was built
under; :func:`why_stale` compares them with the km that runs it, and the run is refused when they differ.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from typing import Any


def freeze(pack: Any) -> str:
    """The pack as ONE JSON text, without its label in a batch (``item_id``: given at :func:`thaw`). A text
    and not an object: the request prints the fields of a passage in the order the pack holds them, and every
    writer of a pack file sorts keys. Nor its merge cells, which the model is not shown: the pair carries its
    cell (``link["cell"]``), and a label stays good for the text it was given on (:func:`pack_sha`)."""
    out = dataclasses.asdict(pack)
    out.pop("item_id")
    out["extra"].pop("cells", None)
    return json.dumps(out, ensure_ascii=False)


def pack_sha(text: str) -> str:
    """The identity of what a reader saw: a label is only good for the pack it was given on."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def thaw(text: str, item_id: str, cell: str = "") -> Any:
    """The pack again, saying the merge cell its two rows fall in, as ``build_pack`` has it say: the stage
    reads it to know what it shows first ([graph.link].first_without_claims). A frozen side is one row."""
    from km.claims.adjudication.features import SideFacts
    from km.graph.link.packs import LinkPack, LinkSidePack

    frozen = json.loads(text)

    def side(s: Mapping[str, Any]) -> Any:
        facts = {**s["facts"], "aliases": tuple(s["facts"]["aliases"])}
        return LinkSidePack(
            **{
                **s,
                "facts": SideFacts(**facts),
                "claims": tuple(dict(c) for c in s["claims"]),
                "passages": tuple(dict(p) for p in s["passages"]),
            }
        )

    pack = LinkPack(
        **{**frozen, "item_id": item_id, "left": side(frozen["left"]), "right": side(frozen["right"])}
    )
    pack.extra["cells"] = [cell]
    return pack


def sent_prompts(toml: Mapping[str, Any]) -> tuple[str, str, str]:
    """The first question, the swapped re-ask and the containment question as km SENDS them by this km.toml:
    the way of asking of [graph.link] changes the reply they ask for (``""``: that question is off)."""
    from km.graph.link import decide

    serve = decide.configure(toml)
    first, swapped, third = decide._prompts(serve.cfg)  # noqa: SLF001 — km has no public reader
    says = serve.asking.system_prompt
    return says(first, first=True), says(swapped, first=False), says(third, first=False)


def built_under(toml: Mapping[str, Any]) -> dict[str, Any]:
    """What this km builds a pack by: the pack's version and the link rules in force
    (``decide.scoring_sha``)."""
    from km.graph.contract.levers import graph_levers
    from km.graph.link import packs

    rules = graph_levers(toml).link_rules()
    return {"version": packs.WITNESS_VERSION if rules else packs.PACK_VERSION, "rules": dict(rules)}


def why_stale(built: Mapping[str, Any] | None, toml: Mapping[str, Any]) -> str | None:
    """``None`` when this km builds packs as ``built`` says; else the reason the pair cannot be asked."""
    now = built_under(toml)
    if built == now:
        return None
    return f"the pair was packed under {built}, this km packs pairs under {now}: rebuild the link pairs"
