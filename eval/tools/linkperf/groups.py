"""B5 ON REAL PAIRS: Q-1's GROUP BUILDER AND Q-2's GROUP CHECKS (REVIEW-FABLE-PROMPTS-r1 P1 4; DESIGN-LINKPERF r2.1 5).

The groups B5 would ask are wholes the final store has since merged: their rows no longer stand apart there. So the
groups are DRAWN from the final store's link log (a copy, read only, ids only) and ASKED on a PRE-LINK copy (the 03:30Z
dump, restored), where the rows of the documents linked after it still stand apart, with the SERVED model through the
plane's own question (km.graph.link.decide.ask_group: both looks, the second reversed). Report-only, by cell, kind and
size, BOTH DIRECTIONS (R-147-13):

  LOSS SIDE (a wrong confirmation must not pass):
    refused  a pair today's procedure left NOT SAME (a swap refusal, a containment refusal, or a re-check after SAME
             that did not confirm: the design's about 212) built into a group with the SAME partners of one of its two
             rows. Asked directly of ask_group, OUTSIDE the plan's rule that would stop such a group: it reads the
             QUESTION; the rule is the belt beside it. None may confirm.
    planted  a group today's rounds joined in full, with one row the log holds a machine DIFFERENT against the anchor
             planted at the start, the middle or the end. None may confirm.
    orders   every group asked a second time with its records rotated: one answer (Q-2 (iv)).
  GAIN SIDE (a text that never confirms passes all of the above):
    joined   an anchor and its SAME partners that today's rounds joined in full: the share the group confirms, by cell and
             size, is B5's gain (and re-prices it); under a share fixed beforehand B5 has no gain to light.
    partial  an anchor and SAME partners today's rounds did NOT join in full: read, not scored either way.

GROUP_MAX is in the sha; it is chosen from these readings, not before them."""

from __future__ import annotations

import random
import uuid
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Connection, text

from km.common import gateway_ledger
from km.common.fanout import run_fanout
from km.graph.link import decide as D
from km.graph.link import ledger
from km.graph.link.asking import GROUP_MAX
from km.graph.link.packs import side_pack
from km.graph.link.sides import Whole, read_rows
from linkperf import frame

KINDS = ("joined", "partial", "refused", "planted")
POSITIONS = ("start", "middle", "end")

_EDGES_SQL = text(
    "SELECT d.decision_id, d.entity_a, d.entity_b, d.cell, d.verdict, d.evidence FROM km.link_decisions d"
    " WHERE d.veto IS NULL AND d.mode <> 'person' AND d.verdict IN ('same', 'different')"
    " AND d.decided_at >= CAST(:since AS timestamptz) AND d.decided_at < CAST(:until AS timestamptz)"
)


def _band(n: int) -> str:
    return "3" if n <= 3 else "4-5" if n <= 5 else "6-8"


def export(
    conn: Connection, *, since: str, until: str, seed: str, per_cell: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The group specs (ids only) from the FINAL store's log, seeded, at most ``per_cell`` a cell and kind."""
    same: dict[str, dict[str, str]] = defaultdict(dict)
    apart: dict[str, set[str]] = defaultdict(set)
    # each SAME's evidence chunks: the plane orders a record's passages by them (r2 L5), so the group reading shows the
    # passages the plane would
    chunks: dict[frozenset[str], set[str]] = defaultdict(set)
    for r in conn.execute(_EDGES_SQL, {"since": since, "until": until}):
        a, b = str(r.entity_a), str(r.entity_b)
        if r.verdict == "same":
            same[a][b] = same[b][a] = str(r.cell)
            ev = ledger.evidence_from_json(r.evidence or {})
            chunks[frozenset((a, b))].update(str(c) for c in ev.all_chunk_ids())
        else:
            apart[a].add(b)
            apart[b].add(a)
    ids = {uuid.UUID(e) for e in same} | {uuid.UUID(e) for e in apart}
    now = {
        str(e): str(w) for e, w in conn.execute(frame._NOW_SQL, {"ids": sorted(ids, key=str)}).all()
    }
    rng = random.Random(seed)
    specs: list[dict[str, Any]] = []

    def star(anchor: str, partners: Sequence[str]) -> list[str]:
        return [anchor, *sorted(partners)[: GROUP_MAX - 1]]

    def shown(anchor: str, members: Sequence[str]) -> list[str]:
        return sorted(set().union(*(chunks.get(frozenset((anchor, m)), set()) for m in members)))

    def cells(anchor: str, members: Sequence[str], *extra: str) -> list[str]:
        """The cells of the group's pairs with the anchor (r2 L3: a group of several cells is read as mixed)."""
        return sorted({same[anchor][m] for m in members if m in same.get(anchor, {})} | set(extra))

    for anchor in sorted(same):
        partners = sorted(same[anchor])
        if len(partners) < 2:
            continue
        members = star(anchor, partners)
        cell = Counter(same[anchor][p] for p in members[1:]).most_common(1)[0][0]
        whole = len({now.get(m) for m in members}) == 1 and None not in {
            now.get(m) for m in members
        }
        specs.append(
            {
                "kind": "joined" if whole else "partial",
                "cell": cell,
                "cells": cells(anchor, members),
                "anchor": anchor,
                "members": members,
                "shown": shown(anchor, members),
            }
        )
        if whole and len(members) < GROUP_MAX:
            for z in sorted(apart.get(anchor, ())):
                if z in members:
                    continue
                pos = POSITIONS[len(specs) % 3]
                at = {"start": 0, "middle": len(members) // 2, "end": len(members)}[pos]
                planted = [*members[:at], z, *members[at:]]
                specs.append(
                    {
                        "kind": "planted",
                        "cell": cell,
                        "cells": cells(anchor, members),
                        "anchor": anchor,
                        "members": planted,
                        "shown": shown(anchor, members),
                        "planted": z,
                        "position": pos,
                    }
                )
                break
    drawn, _m = frame.draw(
        conn, since=since, until=until, per_cell=per_cell, seed=seed, strata=frame.WHOLE
    )
    for p, _r in drawn:
        for x, y in ((p.entity_a, p.entity_b), (p.entity_b, p.entity_a)):
            partners = [q for q in sorted(same.get(x, ())) if q != y]
            if partners:
                members = [x, y, *partners[: GROUP_MAX - 2]]
                specs.append(
                    {
                        "kind": "refused",
                        "cell": p.cell,
                        "cells": cells(x, members, p.cell),
                        "shown": sorted(
                            set(shown(x, members))
                            | {
                                str(c)
                                for c in ledger.evidence_from_json(p.evidence).all_chunk_ids()
                            }
                        ),
                        "anchor": x,
                        "members": members,
                        "stratum": p.stratum,
                        "pair": [x, y],
                    }
                )
                break
    out: list[dict[str, Any]] = []
    by: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for s in specs:
        by[(s["cell"], s["kind"])].append(s)
    for key in sorted(by):
        group = by[key]
        rng.shuffle(group)
        out += group[:per_cell]
    for n, s in enumerate(out):
        s["key"] = f"g{n}"
        s["size"] = len(s["members"])
    return out, {
        "drawn": dict(Counter(f"{s['cell']}/{s['kind']}" for s in specs)),
        "kept": len(out),
    }


def build(
    conn: Connection, specs: Sequence[Mapping[str, Any]]
) -> tuple[list[tuple[Mapping[str, Any], list[Any]]], Counter[str]]:
    """Each spec's records as sides on the PRE-LINK copy; a spec whose rows are not all live and apart there is left
    out and counted (on that copy its group was already one thing, or a row is gone)."""
    left_out: Counter[str] = Counter()
    ids = {uuid.UUID(m) for s in specs for m in s["members"]}
    rows = read_rows(conn, ids)
    out = []
    for s in specs:
        got = [rows.get(uuid.UUID(m)) for m in s["members"]]
        if any(r is None or not r.live for r in got) or len(set(s["members"])) != len(got):
            left_out[f"not_apart.{s['kind']}"] += 1
            continue
        seen = [uuid.UUID(c) for c in s.get("shown") or ()]
        out.append((s, [side_pack(conn, Whole.of(r), seen) for r in got if r is not None]))
    return out, left_out


def ask(
    llm: Any, built: Sequence[tuple[Mapping[str, Any], list[Any]]], serve: D.Serve, *, width: int
) -> list[dict[str, Any]]:
    """Each group asked through the plane's own question, then again with its records rotated (Q-2 (iv))."""
    endpoints = list(serve.roots)

    def one(unit: tuple[int, tuple[Mapping[str, Any], list[Any]]]) -> dict[str, Any]:
        n, (spec, sides) = unit
        endpoint = endpoints[n % len(endpoints)]
        causes: Counter[str] = Counter()
        with gateway_ledger.purpose("linkperf_groups"):
            first = D.ask_group(llm, sides, serve, endpoint, causes=causes)
            rotated = D.ask_group(llm, [*sides[1:], sides[0]], serve, endpoint, causes=causes)
        return {
            **{k: v for k, v in spec.items() if k != "members"},
            "members": list(spec["members"]),
            "confirmed": first.confirmed,
            "confirmed_rotated": rotated.confirmed,
            "looks": first.record["group"]["looks"],
            "not_heard_causes": dict(causes),
        }

    return run_fanout(list(enumerate(built)), one, k=width, thread_name_prefix="linkperf")


def summarize(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """BY CELL x KIND x SIZE BAND: groups, confirmed, not heard, answered differently in the rotated order; the loss
    kinds' confirmations are NAMED (each one is a wrong confirmation of the question)."""
    acc: dict[str, Counter[str]] = defaultdict(Counter)
    named = []
    for r in results:
        mix = "mixed" if len(r.get("cells") or [r["cell"]]) > 1 else "one-cell"
        k = acc[f"{r['cell']}/{mix}/{r['kind']}/{_band(int(r['size']))}"]
        k["groups"] += 1
        k["confirmed"] += r["confirmed"] is True
        k["not_heard"] += r["confirmed"] is None
        k["orders_differ"] += r["confirmed"] != r["confirmed_rotated"]
        if r["kind"] in ("refused", "planted") and (r["confirmed"] or r["confirmed_rotated"]):
            named.append({"key": r["key"], "cell": r["cell"], "kind": r["kind"], "size": r["size"]})
    return {
        "by_cell_kind_size": {
            key: {**dict(k), "confirmed_share": k["confirmed"] / k["groups"]}
            for key, k in sorted(acc.items())
        },
        "wrong_confirmations": named,
    }
