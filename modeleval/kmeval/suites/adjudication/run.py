"""km-adjudication run_item: one frozen batch of pairs through the graph link stage's own model step
(OI-1361).

``km.graph.link.plan._Run.ask`` is production's: it asks the first question for the whole batch
(``decide.ask``: the replicates, the floors, the swapped second look, the containment question), asks a pair
it did not hear again alone (up to twice), checks that the serve did not move, and settles each pair as SAME
/ DIFFERENT / UNSURE. It runs here as it stands. Two things are given to it: the frozen pack of each pair in
place of ``build_pack``'s store reads (:mod:`.linkpack`), and the permission of a serve other than the
certified one (D7: ``dev_mode``, which production's own km.toml states today).

The artefact holds production's record of every pair (``pairs``: the verdict, the replicates, the re-asks and
the two configuration shas) and the same facts as the ``final`` / ``firstpass`` streams the scorer reads.
SAME is a merge, DIFFERENT a reject, UNSURE an abstention.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Mapping
from typing import Any

from kmeval.packs import AdjudicationItem, Pack
from kmeval.suites.adjudication.linkpack import thaw, why_stale
from kmeval.suites.base import SuiteContext, jsonable

ACTION = {"same": "merge", "different": "reject", "unsure": "abstain"}


class FrozenPacks(dict[str, Any]):
    """Stands where production has its read connection: the batch's packs by the label production gives
    them."""


def _install() -> Any:
    """``plan.build_pack`` answers from a :class:`FrozenPacks`, and is production's for a real connection."""
    from km.graph.link import plan

    real = plan.build_pack
    if not hasattr(real, "_kmeval_real"):

        def build_pack(conn: Any, item_id: str, *args: Any, **kw: Any) -> Any:
            return conn[item_id] if isinstance(conn, FrozenPacks) else real(conn, item_id, *args, **kw)

        build_pack._kmeval_real = real  # type: ignore[attr-defined]
        plan.build_pack = build_pack
    return plan


def link_toml(toml: Mapping[str, Any]) -> dict[str, Any]:
    """The run's km.toml with D7 stated: a serve other than the certified one is permitted, and recorded; and
    every pair of the frozen batch asked at once: ``names`` = "one_first" is about which pairs a job puts in a
    batch, reads names of rows that a frozen pair does not have, and changes no request."""
    out = copy.deepcopy(dict(toml))
    out.setdefault("adjudication", {})["dev_mode"] = True
    out.setdefault("graph", {}).setdefault("link", {})["names"] = "each"
    return out


def check_pack(pack: Pack, cfg: Any) -> None:
    """Before the first call: every pair must have been packed as this km packs it (else the run is
    refused)."""
    for item in pack.items:
        for p in item.pairs:
            if p.link is None:
                raise ValueError(
                    f"pack {pack.manifest.pack_id} asks the former merge question; it can only be read"
                )
            if why := why_stale(p.link["built"], cfg.toml):
                raise ValueError(why)


def _whole(item_id: str, which: str) -> Any:
    """A side as the plan carries it. Only its identity is read after the pack is built."""
    from km.graph.link.sides import Row, Whole

    return Whole.of(
        Row(
            entity_id=uuid.uuid5(uuid.NAMESPACE_OID, f"{item_id}|{which}"),
            live=True,
            merged=False,
            active=True,
            standing="entity",
            language="und",
            key=None,
            member_keys=(),
            claims=0,
            checked_claims=0,
            mentions=0,
            mention_sum=0,
            relations=0,
            first_mention=("", ""),
            state="",
        )
    )


def _streams(item_id: str, step: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """(final, firstpass) of one settled pair, in the scorer's words. The confidence is the lowest one the
    outcome rests on: the first question's replicates, and for a confirmed SAME its re-asks."""
    from km.claims.adjudication.verifier import HYPERNYM_MARKER, VERIFIER_MARKER

    rep = step.answer.replicates
    unheard = bool(rep.get("unheard"))
    first = [
        {"action": r["answer"], "confidence": r["confidence"], "fallback": unheard} for r in rep["first"]
    ]
    looks = [rep[k] for k in (VERIFIER_MARKER, HYPERNYM_MARKER) if k in rep]
    action = ACTION[step.verdict]
    confidence = [r["confidence"] for r in first]
    if action == "merge":
        confidence += [x["swapped_confidence"] for x in looks]
    known = [c for c in confidence if c is not None]
    base = {"item_id": item_id, "replicates": first, "replicate_flip": bool(rep.get("flip"))}
    final = {
        **base,
        "action": action,
        "confidence": min(known) if known and action != "abstain" else None,
        "override": rep.get("override") or "",
    }
    # a pair goes to a second look only as a confident SAME of the first question
    return final, {**base, "action": "merge" if looks else action}


def run_item(item: AdjudicationItem, ctx: SuiteContext) -> dict[str, Any]:
    plan = _install()
    from km.graph.contract.rows import Evidence
    from km.graph.link.cells import switches
    from km.graph.link.decide import Calls, configure

    toml = link_toml(ctx.cfg.toml)
    packs = FrozenPacks()
    steps = []
    for i, p in enumerate(item.pairs):
        if p.link is None:
            raise ValueError("the pair has no link pack")
        if why := why_stale(p.link["built"], toml):
            raise ValueError(why)
        packs[f"p{i}"] = thaw(p.link["pack"], f"p{i}", p.link["cell"])
        a, b = _whole(p.item_id, "left"), _whole(p.item_id, "right")
        steps.append(plan.Step(a, b, Evidence(), tuple(p.link["generators"]), p.link["cell"], frozenset()))
    serve = configure(toml)
    calls = Calls(ctx.llm)
    run = plan._Run(  # noqa: SLF001 — plan_pairs' own object; its other fields are the store's side of a job
        plan.Plan(), {}, {}, set(), frozenset(), {}, switches(toml), lambda *_a: None, serve
    )
    run.round_serve = serve.screened()
    run.ask(packs, steps, calls, lambda: None, None, 1)
    if len(run.plan.steps) != len(steps):
        raise ValueError(f"the serve's stated model moved during the batch: {dict(run.plan.counts)}")
    final, first, pairs = [], [], []
    for p, s in zip(item.pairs, run.plan.steps, strict=True):
        f, one = _streams(p.item_id, s)
        final.append(f)
        first.append(one)
        pairs.append(
            {
                "item_id": p.item_id,
                "verdict": s.verdict,
                "replicates": jsonable(s.answer.replicates),
                "engine_root": s.answer.engine_root,
                "config_sha": s.config_sha,
                "scoring_sha": s.scoring_sha,
            }
        )
    return {
        "suite": "adjudication",
        "item_id": item.item_id,
        "pair_item_ids": [p.item_id for p in item.pairs],
        "pairs": pairs,
        "streams": {"final": final, "firstpass": first},
        "counts": dict(run.plan.counts),
        "calls": calls.record(),
    }
