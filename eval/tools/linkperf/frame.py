"""THE FRAME AND ITS REQUESTS, FROM A COPY, READ ONLY (DESIGN-LINKPERF r2.1 8 T-1 (a)/(b), 5 Q-1).

A FRAME is a fixed, seeded sample of this run's decided link pairs, by cell and stratum:
  random     any machine decision with its first looks recorded;
  disagree   the two first looks gave different actions (production records these unsure);
  crossed    the same action, one look at or above the merge bar and one below it.
Each pair keeps what production recorded (the verdict, each look's action and confidence, the swap's answer): no text.
A side merged away since is read as the whole it is now part of (the store's own merged_into chain), so its pack is the
pack a re-ask would show today; a pair whose two sides are one whole now (a merge made since) is NOT in the frame. Both
are counted by stratum and verdict in the manifest: the frame under-holds the pairs that merged, a stated bias.

THE REQUESTS of a frame are captured THROUGH THE PLANE (km.graph.link.decide.ask) with a recorder for an engine: the recorder
answers each request as production answered that pair (pass 1 from the recorded looks, the swap and the containment re-ask
from the recorded swap answer), so the stream holds the batches, their singleton re-sends never, and the swapped and
containment re-asks of the recorded confident merges, in today's format and in any candidate asking. Each request is stored
ONCE with the number of looks it is sent (the second byte-identical, after the first returns, as production sends it).
Requests carry corpus text: they are written only under a ``local-only`` directory (LANE.09)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, text

from km.graph.link import asking as A
from km.graph.link import decide as D
from km.graph.link import ledger
from km.graph.link.packs import LinkPack, build_pack
from km.graph.link.sides import Whole, read_rows

STRATA = (
    "random",
    "disagree",
    "crossed",
    "swap_refused",
    "containment_refused",
    "after_same_refused",
    "anchor4",
)
#: Q-1's named strata read WHOLE where small (design 5 Q-1): no per-cell cap
WHOLE = ("swap_refused", "containment_refused", "after_same_refused")

_STRATUM_SQL = {
    "random": "TRUE",
    "disagree": (
        "jsonb_array_length(d.replicates -> 'first') >= 2"
        " AND d.replicates -> 'first' -> 0 ->> 'answer' <> d.replicates -> 'first' -> 1 ->> 'answer'"
    ),
    "crossed": (
        "jsonb_array_length(d.replicates -> 'first') >= 2"
        " AND d.replicates -> 'first' -> 0 ->> 'answer' = d.replicates -> 'first' -> 1 ->> 'answer'"
        " AND (CAST(d.replicates -> 'first' -> 0 ->> 'confidence' AS float) >= :bar)"
        " <> (CAST(d.replicates -> 'first' -> 1 ->> 'confidence' AS float) >= :bar)"
    ),
    "swap_refused": "(d.replicates -> 'verifier_pass' ->> 'confirmed') = 'false'",
    "containment_refused": "(d.replicates -> 'verifier_hypernym' ->> 'confirmed') = 'false'",
    # the design's about 212: a pair of ROWS asked again after an earlier SAME on the same two rows (a chain round's
    # re-check: round one's A-C SAME, round two's AB-C, whose head is A again) that was NOT SAME this time; B5 replaces
    # exactly these looks, so no group may confirm over one. Matched by the two ENTITY IDS, never by name keys: by name
    # keys every namesake pair after any earlier SAME of the same two names was counted (T-1: 2,363 against ~212).
    "after_same_refused": (
        "d.verdict <> 'same' AND EXISTS (SELECT 1 FROM km.link_decisions e WHERE e.decision_id < d.decision_id"
        " AND e.verdict = 'same' AND e.veto IS NULL AND e.mode <> 'person'"
        " AND least(e.entity_a, e.entity_b) = least(d.entity_a, d.entity_b)"
        " AND greatest(e.entity_a, e.entity_b) = greatest(d.entity_a, d.entity_b))"
    ),
    "anchor4": (
        "d.entity_a IN (SELECT x.e FROM (SELECT entity_a AS e FROM km.link_decisions"
        " WHERE decided_at >= CAST(:since AS timestamptz) AND decided_at < CAST(:until AS timestamptz)"
        " UNION ALL SELECT entity_b FROM km.link_decisions"
        " WHERE decided_at >= CAST(:since AS timestamptz) AND decided_at < CAST(:until AS timestamptz)) x"
        " GROUP BY x.e HAVING count(*) >= 4)"
    ),
}


def frame_sql(stratum: str) -> Any:
    """One stratum's seeded draw, ``per_cell`` a cell, of machine decisions in the window with recorded first looks."""
    order = (
        "md5(d.entity_a::text || :seed), d.decision_id"
        if stratum == "anchor4"
        else "md5(d.decision_id::text || :seed)"
    )
    return text(
        "SELECT * FROM (SELECT d.decision_id, d.entity_a, d.entity_b, d.cell, d.verdict, d.replicates, d.evidence,"
        f" d.generators, row_number() OVER (PARTITION BY d.cell ORDER BY {order}) AS nth"
        " FROM km.link_decisions d WHERE d.veto IS NULL AND d.mode <> 'person' AND d.replicates ? 'first'"
        " AND jsonb_typeof(d.replicates -> 'first') = 'array'"
        " AND d.decided_at >= CAST(:since AS timestamptz) AND d.decided_at < CAST(:until AS timestamptz)"
        f" AND ({_STRATUM_SQL[stratum]})) s WHERE s.nth <= :n ORDER BY s.cell, s.nth"
    )


@dataclass(frozen=True)
class FramePair:
    """One decided pair: ids and what production recorded, no text."""

    key: str
    decision_id: int
    entity_a: str
    entity_b: str
    cell: str
    stratum: str
    verdict: str
    first: tuple[tuple[str, float | None], ...]
    swapped: tuple[str, float | None] | None
    hypernym: tuple[str, float | None] | None
    #: the decision's evidence and generators, so its pack can be built on ANOTHER copy (a pre-link one, where a pair
    #: merged since still stands apart: Q-1's lost-merge direction). Local-only: the evidence names mention surfaces.
    evidence: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    generators: tuple[str, ...] = ()

    def as_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def rows_of(pairs: Sequence[FramePair]) -> list[tuple[FramePair, Any]]:
    """The frame's pairs with their own recorded evidence, for :func:`build_packs` on any copy."""
    from types import SimpleNamespace

    return [(p, SimpleNamespace(evidence=dict(p.evidence), generators=p.generators)) for p in pairs]


def _look(raw: Mapping[str, Any] | None) -> tuple[str, float | None] | None:
    if not isinstance(raw, Mapping) or not raw.get("swapped_action"):
        return None
    conf = raw.get("swapped_confidence")
    return str(raw["swapped_action"]), None if conf is None else float(conf)


def draw(
    conn: Connection,
    *,
    since: str,
    until: str,
    per_cell: int,
    seed: str,
    strata: Sequence[str] = STRATA,
    bar: float = 0.90,
) -> tuple[list[tuple[FramePair, Any]], dict[str, Any]]:
    """The frame's pairs, each with its decision row, and the manifest's counts (drawn, kept, left out by why)."""
    out: list[tuple[FramePair, Any]] = []
    counts: Counter[str] = Counter()
    # a pair may be in a selected stratum AND in the random draw: each stratum is its own draw (the random one stays
    # uniform, so a population rate can be read from it), keyed by stratum
    for stratum in strata:
        n = 10**9 if stratum in WHOLE else per_cell
        rows = conn.execute(
            frame_sql(stratum),
            {"since": since, "until": until, "n": n, "seed": seed, "bar": bar},
        ).all()
        for r in rows:
            counts[f"drawn.{stratum}.{r.verdict}"] += 1
            first = tuple(
                (
                    str(x.get("answer")),
                    None if x.get("confidence") is None else float(x["confidence"]),
                )
                for x in (r.replicates or {}).get("first") or []
            )
            pair = FramePair(
                key=f"{stratum}:{r.decision_id}",
                decision_id=int(r.decision_id),
                entity_a=str(r.entity_a),
                entity_b=str(r.entity_b),
                cell=str(r.cell),
                stratum=stratum,
                verdict=str(r.verdict),
                first=first,
                swapped=_look((r.replicates or {}).get("verifier_pass")),
                hypernym=_look((r.replicates or {}).get("verifier_hypernym")),
                evidence=dict(r.evidence or {}),
                generators=tuple(r.generators or ()),
            )
            out.append((pair, r))
    return out, {"counts": dict(sorted(counts.items()))}


#: each row's whole now: the end of its merged_into chain
_NOW_SQL = text(
    "WITH RECURSIVE up AS (SELECT entity_id AS e, entity_id AS at FROM km.entities"
    " WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT up.e, x.merged_into FROM up JOIN km.entities x ON x.entity_id = up.at"
    " WHERE x.merged_into IS NOT NULL)"
    " SELECT up.e, up.at FROM up JOIN km.entities y ON y.entity_id = up.at WHERE y.merged_into IS NULL"
)

_BY_IDS_SQL = text(
    "SELECT d.decision_id, d.evidence, d.generators FROM km.link_decisions d"
    " WHERE d.decision_id = ANY(CAST(:ids AS bigint[]))"
)


def pair_from_json(raw: Mapping[str, Any]) -> FramePair:
    def look(x: Any) -> tuple[str, float | None] | None:
        return None if not x else (str(x[0]), None if x[1] is None else float(x[1]))

    return FramePair(
        key=str(raw["key"]),
        decision_id=int(raw["decision_id"]),
        entity_a=str(raw["entity_a"]),
        entity_b=str(raw["entity_b"]),
        cell=str(raw["cell"]),
        stratum=str(raw["stratum"]),
        verdict=str(raw["verdict"]),
        first=tuple(x for x in map(look, raw.get("first") or []) if x is not None),
        swapped=look(raw.get("swapped")),
        hypernym=look(raw.get("hypernym")),
        evidence=dict(raw.get("evidence") or {}),
        generators=tuple(raw.get("generators") or ()),
    )


#: The design's count of re-checks after SAME that did not confirm (DESIGN-LINKPERF r2.1 3 B5): the after_same_refused
#: stratum is read against it at capture (r2 L6). It matches an earlier SAME by the two ENTITY IDS (a decision names the
#: wholes' heads, so a re-ask whose head changed as the whole grew is missed: a shortfall is said with the figure), and
#: the design's figure is of its own window (to the 03:20Z cut-off): a frame over another window differs by that too.
DESIGN_AFTER_SAME_REFUSED = 212


def after_same_check(drawn: Sequence[tuple[FramePair, Any]]) -> dict[str, Any]:
    n = sum(1 for p, _r in drawn if p.stratum == "after_same_refused")
    return {
        "read": n,
        "design_about": DESIGN_AFTER_SAME_REFUSED,
        "ratio": n / DESIGN_AFTER_SAME_REFUSED,
        "note": "below the design's figure: re-asks whose head changed as the whole grew are missed by the entity-id"
        " match, or the window differs; say so with the figure"
        if n < 0.8 * DESIGN_AFTER_SAME_REFUSED
        else "above the design's figure: a wider window, or a wider match than the design's; say so with the figure"
        if n > 1.25 * DESIGN_AFTER_SAME_REFUSED
        else "",
    }


def by_ids(conn: Connection, pairs: Sequence[FramePair]) -> list[tuple[FramePair, Any]]:
    """A frame read back: each pair with its decision row's evidence and generators."""
    rows = {
        int(r.decision_id): r
        for r in conn.execute(_BY_IDS_SQL, {"ids": [p.decision_id for p in pairs]})
    }
    return [(p, rows[p.decision_id]) for p in pairs if p.decision_id in rows]


def build_packs(
    conn: Connection, drawn: Sequence[tuple[FramePair, Any]]
) -> tuple[list[tuple[FramePair, LinkPack]], Counter[str]]:
    """Each pair's pack as the deployed code builds it today (sides in the plan's order); a pair with a row merged away
    or gone is left out and counted."""
    left_out: Counter[str] = Counter()
    ids = {uuid.UUID(x) for p, _r in drawn for x in (p.entity_a, p.entity_b)}
    now = {e: r for e, r in conn.execute(_NOW_SQL, {"ids": sorted(ids, key=str)}).all()}
    rows = read_rows(conn, set(now.values()))
    out: list[tuple[FramePair, LinkPack]] = []
    for p, r in drawn:
        na, nb = now.get(uuid.UUID(p.entity_a)), now.get(uuid.UUID(p.entity_b))
        if na is None or nb is None or na == nb:
            left_out[f"one_whole_now.{p.stratum}.{p.verdict}"] += 1
            continue
        ra, rb = rows.get(na), rows.get(nb)
        if ra is None or rb is None or not (ra.live and rb.live):
            left_out[f"not_live.{p.stratum}.{p.verdict}"] += 1
            continue
        if (na, nb) != (uuid.UUID(p.entity_a), uuid.UUID(p.entity_b)):
            left_out[f"read_as_its_whole_now.{p.stratum}.{p.verdict}"] += 1
        a, b = Whole.of(ra), Whole.of(rb)
        a, b = (a, b) if a.order <= b.order else (b, a)
        evidence = ledger.evidence_from_json(r.evidence or {})
        out.append((p, build_pack(conn, p.key, a, b, evidence, tuple(r.generators or ()))))
    return out, left_out


# ------------------------------------------------------------------------------------------------- capture the requests


class Recorder:
    """An engine that answers as production did and records every request (a stand-in: nothing is sent anywhere)."""

    def __init__(self, pairs: Mapping[str, FramePair], first_prompt: str) -> None:
        self.pairs = pairs
        self.first_prompt = first_prompt
        self.requests: list[dict[str, Any]] = []
        self._looks: Counter[str] = Counter()

    def _kind(self, system: str) -> str:
        if system == self.first_prompt:
            return "pass1"
        return "hypernym" if A.RELATION_MARKER in system or '"relation"' in system else "swap"

    def generate(self, messages: list[dict], **kw: Any) -> str:
        blob = json.dumps(messages, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
        look = self._looks[digest]
        self._looks[digest] += 1
        system = messages[0]["content"]
        kind = self._kind(system)
        body = json.loads(messages[-1]["content"])
        ids = [str(p["id"]) for p in (body["pairs"] if isinstance(body, dict) else body)]
        if look == 0:
            self.requests.append(
                {
                    "digest": digest,
                    "kind": kind,
                    "ids": ids,
                    "cells": sorted({self.pairs[i].cell for i in ids if i in self.pairs}),
                    "messages": messages,
                    "max_tokens": kw.get("max_tokens", 4096),
                    "looks": 1,
                }
            )
        else:
            for req in reversed(self.requests):
                if req["digest"] == digest:
                    req["looks"] = max(req["looks"], look + 1)
                    break
        rows = []
        for i in ids:
            p = self.pairs.get(i)
            said: tuple[str, float | None] | None = None
            if p is not None:
                if kind == "pass1":
                    said = p.first[min(look, len(p.first) - 1)] if p.first else None
                else:
                    said = (p.hypernym if kind == "hypernym" else p.swapped) or (
                        p.first[0] if p.first else None
                    )
            action, conf = said or ("abstain", 0.5)
            rows.append({"id": i, "verdict": action, "confidence": 0.5 if conf is None else conf})
        compact = "ONE LINE per input id" in system
        relation = kind == "hypernym"
        if compact:
            return "\n".join(
                f"{r['id']} {'variant ' if relation else ''}{r['verdict']} {r['confidence']}"
                for r in rows
            )
        return json.dumps(
            [
                {**r, **({"relation": "variant"} if relation else {}), "why": "recorded"}
                for r in rows
            ]
        )


def recording_serve(toml: Mapping[str, Any]) -> D.Serve:
    """The serve of ``toml`` with a stated stand-in root: the recorder is asked, nothing is screened or called."""
    serve = D.configure(toml)
    endpoint = serve.cfg.endpoints[0] if serve.cfg.endpoints else "km-extract-1"
    cfg = dataclasses.replace(serve.cfg, serve_roots=((endpoint, "recorded"),))
    return dataclasses.replace(serve, cfg=cfg)


def capture(
    packs: Sequence[tuple[FramePair, LinkPack]], toml: Mapping[str, Any], *, label: str
) -> list[dict[str, Any]]:
    """Every request the plane under ``toml`` sends for the frame, by cell and stratum (one plan round each, the packs
    in the plan's order), each stored once with its look count; labelled with the format and its scoring sha."""
    serve = recording_serve(toml)
    first = serve.asking.system_prompt(D._prompts(serve.cfg)[0], first=True)
    groups: dict[tuple[str, str], list[tuple[FramePair, LinkPack]]] = {}
    for p, pack in packs:
        groups.setdefault((p.cell, p.stratum), []).append((p, pack))
    out: list[dict[str, Any]] = []
    for (cell, stratum), members in sorted(groups.items()):
        members.sort(
            key=lambda x: (x[1].left.facts.canonical_name, x[1].right.facts.canonical_name)
        )
        # production's own labels: p0, p1, ... over the round, so a reply is as long as production's
        packs_ = [dataclasses.replace(pk, item_id=f"p{i}") for i, (_p, pk) in enumerate(members)]
        recorder = Recorder({f"p{i}": p for i, (p, _pk) in enumerate(members)}, first)
        D.ask(D.Calls(recorder), packs_, serve, width=1)
        sides = {pk.item_id: (pk.left.facts.entity_id, pk.right.facts.entity_id) for pk in packs_}
        for n, req in enumerate(recorder.requests):
            out.append(
                {
                    **req,
                    **sides_shown(req, sides),
                    "pairs": [recorder.pairs[i].key for i in req["ids"] if i in recorder.pairs],
                    "rid": f"{label}:{cell}:{stratum}:{n}",
                    "format": label,
                    "scoring_sha": serve.scoring_sha,
                    "cell": cell,
                    "stratum": stratum,
                }
            )
    return out


def sides_shown(req: Mapping[str, Any], sides: Mapping[str, tuple[str, str]]) -> dict[str, int]:
    """What a request shows of its pairs' sides (REVIEW-FABLE-PROMPTS-r1 P3 d, counted at capture, never reconstructed):
    two side packs a pair today; the records sides-once shows; the distinct entities behind them. Sides-once joins
    sides by their whole payload, and a side's passages follow its pair's own evidence, so one entity may show twice."""
    body = json.loads(req["messages"][-1]["content"])
    pairs = body["pairs"] if isinstance(body, dict) else body
    shown = len(body["records"]) if isinstance(body, dict) else 2 * len(pairs)
    entities = {e for p in pairs for e in sides.get(str(p["id"]), ())}
    return {
        "side_packs_today": 2 * len(pairs),
        "records_shown": shown,
        "distinct_entities": len(entities),
    }


def saving(requests: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The sides-once saving of a capture, pass 1 only: side packs today, records shown, distinct entities."""
    first = [r for r in requests if r.get("kind") == "pass1"]
    today = sum(int(r.get("side_packs_today") or 0) for r in first)
    shown = sum(int(r.get("records_shown") or 0) for r in first)
    return {
        "pass1_requests": len(first),
        "side_packs_today": today,
        "records_shown": shown,
        "distinct_entities": sum(int(r.get("distinct_entities") or 0) for r in first),
        "fewer_side_packs": None if not today else 1 - shown / today,
    }


def candidate_toml(base: Mapping[str, Any], switches: Mapping[str, Any]) -> dict[str, Any]:
    """``base`` with [graph.link] set to these switches (a copy; km.toml is never written)."""
    toml = json.loads(json.dumps(base, default=str))
    toml.setdefault("graph", {}).setdefault("link", {}).update(dict(switches))
    return toml


def parse_switches(spec: str) -> dict[str, Any]:
    """``reply=compact,sides=once,group=true,pack=compact`` -> the [graph.link] values (checked by the lever reader)."""
    out: dict[str, Any] = {}
    for part in filter(None, (s.strip() for s in spec.split(","))):
        key, _, value = part.partition("=")
        out[key] = {"true": True, "false": False}.get(value, value)
    from km.graph.contract.levers import graph_levers

    A.Asking.of(graph_levers({"graph": {"link": out}}))
    return out
