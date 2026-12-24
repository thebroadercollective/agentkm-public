"""THE CHAIN'S ROUTING AND PAYLOAD (CONTRACT-K3 section 4; DESIGN-KG r1.5 1.0 A-1; REVIEW-L1a-code MAJOR-2 (c)).

WHO QUEUES WHAT. Each handler of the per-document chain queues ONLY the next stage, in its own commit:

    [graph].enabled off   relate -> contradict                      (today's chain)
    [graph].enabled on    relate -> admit -> link -> contradict

ONLY RELATE READS THE LEVER. `admit` and `link` always route onward, so a job that was queued before a flip finishes
its document's chain whichever way the lever went.

WHAT THE JOB CARRIES: ``{"entity_ids": [...]}`` (sorted uuid strings, unique), today's relate -> contradict payload,
with ``doc_id`` on the job. (``run_job`` adds the claimed job's ``rerun`` key; a reader ignores keys it does not know.)
The ids are the subject rows AS THEY STAND AFTER THE HANDLER'S OWN WRITES in that commit:

* relate   the document's touched rows (the fact subjects and both ends of its relations), as today;
* admit    the same rows, holders included (contradict reads a holder inside its document), plus the rows a detach
           minted for this document, less the rows that hold nothing of this document any more;
* link     each merged-away row replaced by its SURVIVOR, duplicates dropped: contradict and the page regen never see
           a loser's id.

THE EMPTY LIST: no hop is queued (as relate does today). A document whose mentions are all listed-only has no subject
row to admit, link or compare.

THE PAGE REGEN WHILE THE TENSION PRODUCER IS OFF (OI-1138 L-4): the handler that queues `contradict` calls
km.synth.regen_pages.enqueue_regen_pages_when_producer_off(conn, ids) with the SAME ids in the same commit: relate on
today's chain, `link` on the graph's. With the lever on, relate does not call it (its ids are from before the merges).

THE PERSONAL STORE runs the same chain: `link` reads nothing there and passes its payload on unchanged (R-147-80).

THE INTERIM RULE: [graph].enabled is unsupported, in a rehearsal too, until BOTH bodies (lanes L2 and L3a) are on
main: the CF-1 stubs raise GraphStageNotBuilt, so a document's chain would end there, 'failed'.

Pure functions: no I/O, no lever read (the caller passes the lever's value).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from km.graph.contract.ids import unique_uuids
from km.graph.contract.vocab import STAGE_ADMIT, STAGE_LINK
from km.graph.errors import ContractViolation

__all__ = [
    "CHAIN_TODAY",
    "CHAIN_WITH_GRAPH",
    "ENTITY_IDS_KEY",
    "chain_entity_ids",
    "chain_payload",
    "next_stage",
]

CHAIN_TODAY: tuple[str, ...] = ("relate", "contradict")
CHAIN_WITH_GRAPH: tuple[str, ...] = ("relate", STAGE_ADMIT, STAGE_LINK, "contradict")
ENTITY_IDS_KEY = "entity_ids"


def next_stage(stage: str, *, graph_enabled: bool) -> str:
    """The ONE stage the handler of ``stage`` queues. ``graph_enabled`` is read for `relate` only (see above)."""
    chain = CHAIN_WITH_GRAPH if graph_enabled or stage in (STAGE_ADMIT, STAGE_LINK) else CHAIN_TODAY
    if stage not in chain[:-1]:
        raise ContractViolation(
            "the chain: this stage queues no next stage of relate .. contradict"
        )
    return chain[chain.index(stage) + 1]


def chain_payload(entity_ids: Iterable[object]) -> dict[str, list[str]] | None:
    """The next job's payload, or ``None`` when there is nothing to hand on: queue no job then."""
    ids = unique_uuids(entity_ids, ENTITY_IDS_KEY)
    return {ENTITY_IDS_KEY: [str(i) for i in ids]} if ids else None


def chain_entity_ids(payload: Mapping[str, Any]) -> tuple[uuid.UUID, ...]:
    """The subject rows a claimed `admit` / `link` job names (sorted, unique). A payload without a non-empty list is
    refused: no handler queues one."""
    raw = payload.get(ENTITY_IDS_KEY)
    if not isinstance(raw, list) or not raw:
        raise ContractViolation("the chain: a payload names a non-empty list of subject rows")
    return unique_uuids(raw, ENTITY_IDS_KEY)
