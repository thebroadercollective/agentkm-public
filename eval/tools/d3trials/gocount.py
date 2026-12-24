"""The call count a trial's GO packet states, computed from the pack (brief 6.4: "a GO-packet draft per trial with
the call count computed from the pack").

A request is one decide() call; a pass is one question answered (T0 asks two questions per request, so its card
counts passes: "360 passes (300 + 30 second calls + 30 option-order calls)"). The held-out split adds the two
10 % slices, rounded up; a DEV split adds none. :func:`pack_counts` reads the sizes from a loaded frozen pack;
:func:`call_counts` takes planned sizes, which is how the drafts are written before a pack exists — the GO packet
recomputes them from the frozen manifest.
"""

from __future__ import annotations

from typing import Any

from d3trials.driver import slice_size
from d3trials.pack import Pack
from d3trials.score import load_rule
from d3trials.spec import TrialSpec, load_questions


def call_counts(spec: TrialSpec, sizes: dict[str, int]) -> dict[str, Any]:
    nq = len(load_questions(spec))
    out: dict[str, Any] = {}
    req = passes = 0
    for split, n in sizes.items():
        if split not in spec.splits:
            raise ValueError(f"{spec.trial}: no split {split!r}; the trial has {spec.splits}")
        s = slice_size(n) if split == spec.scored_split else 0
        r = n + 2 * s
        out[split] = {"main": n, "second": s, "variant": s, "requests": r, "passes": r * nq}
        req += r
        passes += r * nq
    out["total"] = {"requests": req, "passes": passes}
    return out


def pack_counts(spec: TrialSpec, pack: Pack) -> dict[str, Any]:
    return call_counts(spec, {s: len(pack.split(s)) for s in spec.splits if pack.split(s)})


#: placeholder thresholds, only to enumerate a trial's gates and bars from the rule (no verdict is read)
_ENUM_THR = {
    "T0": {},
    "T1": {"t_clear": 0.9},
    "T2": {"t_admit": 0.5},
    "T3": {"t_reject": 0.3, "t_veto": 0.82},
}

#: card T0 Rev 4 R4-4 (it replaces section 10's paragraph), carried verbatim into its GO packet (the card says so)
T0_DETECTION_LIMIT = (
    "A judge that reads HALF of the too-vague questions as specific is not detected: at the planned 50 questions "
    "per scope class it reads PASS in 0.270 of replicates and NO READING in 0.730, never FAIL; a quarter-blind judge "
    "reads PASS in 0.996. A router that sends a QUARTER of the broad questions to point is not detected either "
    "(PASS 0.146, NO READING 0.847, FAIL 0.007); one that sends half of them reads FAIL in 0.901. The trial can show "
    "a judge blind to vagueness and a router that sends most broad questions to point, or their absence, and "
    "nothing in between; its route verdict says nothing about vague questions, which no gate scores."
)

_EXTRA = {
    "T0": [
        "Beside the d3 calls, gate A2 needs km-generate's own router verdict on every question: 150 calls of the "
        "production router prompt through the gateway on km-generate (enable_thinking stated), part of this "
        "trial's spend (card T0 section 5, pack item 2). The fallback-reach report line (OI-688) costs 150 "
        "query-embedding calls and three index-backed read-only reads per question on the working database. "
        "Neither is made by this harness: km-generate's verdict is a field of the pack (kmgen_route).",
        "Gold: rater round 15 (ROUTE-LABELLED-v1), whose types are not approved (queue item Q23). No reading "
        "before that round has run and the pack is frozen.",
        "Detection limit (card T0 Rev 4 R4-4, verbatim): " + T0_DETECTION_LIMIT,
    ],
    "T1": [
        "Stage A (DEV) is read first. Stop rule: a fit off the grid ends the trial (FAIL when a futility stop, "
        "NO READING otherwise) and no held-out sentence is built. Stage B's natural-unsupported size (100, 150 "
        "or 200) is computed from the stage-A rows before stage B is built (d3card.t1_stage_b_natural). Wave 9 "
        "reads English only.",
        "Staged manifests: the stage-A manifest holds the DEV split only; the stage-B manifest adds the held-out "
        "split and leaves every DEV item unchanged in content (the DEV fit is bound to the pack name and the DEV "
        "split's digest, so a changed DEV item refuses it). Both manifests are pinned, each in its own GO packet. "
        "The one pre-registered top-up (card section 4) is sent in the run root of the first held-out read with "
        "`run --top-up`: every answer already given is kept, only the new items and the slices' growth are sent.",
    ],
    "T3": [
        "DEV is the card's RECORDED session-141 answers on the three owner golds (no call): `t3-recorded-dev` then "
        "`fit`. Their serve was never recorded, so the held-out leg reads CROSS-SERVE (stated on the leg and the "
        "score's pin lines): a named limit of the reading. A called DEV split on today's serve is a card revision.",
        "The held-out pack is the OI-193 frozen gold, built by `t3-pack` (it reads labels). `run --split heldout` "
        "needs `--prereg-tag` and `--prereg-path`: the tagged PREREG must name the pack manifest's and the fit's "
        "sha256, or the leg is refused before any call (GOLD-SPECS.md section 5). MF:63-70: no d3 call on an OI-193 "
        "pair for any other site before this trial's read record.",
        "Not built (report-only in the card): the homonym stratum's full-payload second call (line H2) and the fa "
        "stratum. Gates R2 / R3 / V1 / V2 are design-weighted by draw cell; H1, X1, X2 report-only.",
    ],
    "T2": [
        "Before the reading: the arm-table re-pins of registry rows OI-763, OI-764 and OI-766 are done (brief "
        "6.4; plan step F-T2). The 40-question pilot and its stop rule come first (card T2 section 5).",
        "The pilot's plumbing check (48 to 120 d3 calls) runs through this harness on a DEV-only manifest under "
        "the card's pack name with its own manifest pin, in its own run root: `run --split dev` and `assemble`, "
        "never `fit` for the reading (its DEV digest is not the reading pack's, so no held-out leg of the reading "
        "pack accepts a fit made on it). Staged manifests: the DEV manifest first; the held-out pairs are added "
        "once graded, every DEV pair unchanged in content (the DEV fit is bound to the DEV split's digest).",
    ],
}


def go_draft(spec: TrialSpec, sizes: dict[str, int]) -> str:
    c = call_counts(spec, sizes)
    rule = load_rule()
    gates = rule.TRIALS[spec.trial].counts([], _ENUM_THR[spec.trial])
    lines = [
        f"DRAFT — GO packet for trial {spec.trial[1:]} (plan step F-{spec.trial}), lane d3-harness, session 142. "
        "Not a GO: nothing is run on this draft.",
        "",
        f"Card: {spec.card} (question stamp {spec.card_stamp}). Site informed: {spec.site} (no live path is "
        "changed or called).",
        f"Pack by name: {spec.pack_name}, read only when frozen; its manifest sha256 is pinned in this packet "
        "before any call (the harness refuses another name, trial or hash).",
        "",
        "Call count (computed from the planned sizes; recomputed from the frozen manifest with `d3trials count`):",
    ]
    for split in spec.splits:
        if split in c:
            s = c[split]
            lines.append(
                f"  {split}: {s['main']} items + {s['second']} second calls + {s['variant']} variant calls = "
                f"{s['requests']} requests, {s['passes']} question passes"
            )
    lines.append(
        f"  total: {c['total']['requests']} requests, {c['total']['passes']} question passes"
    )
    lines += [
        "",
        "Route: the gateway route /km/decide/v1/systemone through the dispatcher, admitted under the stable name; "
        "the engine's cap of 4 in flight (R-142-14). The width is read through the resolver (decide_width), never "
        "above it. Serial with the other trials on the single d3 engine, and ONE LEG AT A TIME: the cap holds per "
        "leg, so two shards or two trials run at once would put twice the cap in flight while the dispatcher does "
        "not count. Shards split the work over time, never in parallel.",
        "Engine identity: read before and after every leg (the identity bracket), root, engine version and "
        "prefix-caching flag; a change voids the leg and stops the run.",
        "Serving arrangement: asked of the owner before the run (d3 up on its route; R-136-88).",
        "Minimum bars of the trial (queue item Q17; the owner may move a bar before this GO, never after a "
        "reading):",
    ]
    for g in gates:
        if g.kind == "report":
            continue  # a report-only line has no bar (T3's H1 / X1 / X2)
        side = ">=" if g.kind == "lower" else "<="
        lines.append(f"  {g.gid} {side} {g.bar:.2f}")
    if spec.trial == "T1":
        lines.append(
            "  (G1 is one gate per required unsupported class: clause_fused, natural_unsupported, "
            "number_swap, cite_swap)"
        )
    lines += [
        "Scoring: the card's reference rule (d3card.py, sha256-pinned), strict, 200 drift re-scores at seed 0. "
        "The drift pool (card section 4: 250 logit deviations of real repeated d3 calls, summarised in "
        "eval/reports/session-142/lanes/d3-cards/probes/common/drift.out) is handed to the scorer as a JSON list "
        "pinned by sha256: owed before the scoring, not before the calls.",
        "One read: the held-out split is scored once; a NO READING allows at most the one repeat its cause names "
        "(card section 4).",
        "A leg refused at the bracket's start (the serve is not the pinned one, or its identity is unread: 0 calls) "
        "is logged VOID in its run root, which then reads NO READING for good: the next leg goes to a fresh run "
        "root. A leg killed hard (no close line) or a torn result line does the same. ONE LEG AT A TIME, each in "
        "the foreground or polled (a background command dies at 10 minutes).",
        "A run of 8 plane-unavailable errors stops the leg (exit status 5, logged INTERRUPTED); the calls that got "
        "an error stand (whether they may be re-sent is a controller question of review r1, finding 5).",
    ]
    lines += ["", *_EXTRA[spec.trial], ""]
    return "\n".join(lines) + "\n"
