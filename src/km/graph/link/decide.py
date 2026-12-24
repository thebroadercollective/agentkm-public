"""ASKING THE MACHINE PLANE (DESIGN-KG r1.6 1.5.5 THE DECISION, 5.4 THE SERVE; INV.03b): the configuration a decision is scored
with, its two shas, the serve screen, and the calls. Nothing here reads or writes a table.

THE DOOR is the plane's own, unchanged (km.claims.adjudication.campaign:screen_serve): an unreadable or ambiguous root refuses
with no bypass; a known root other than [adjudication].certified_root refuses unless [adjudication].dev_mode. The unreadable
refusal is raised as km.graph.errors.ServeRootUnreadable, an uncharged outage (choice 17 as ruled, D-2306).

TWO SHAS. ``scoring_sha`` names what the machine scores with: the plane's nine fields, the replicates, the batch size, this
stage's prompt texts and its pack. It is what a cell's gate row pins and what the apply path compares. ``config_sha`` is what
a decision RECORDS: the same, plus the marker of a known different serve and of a cell with no certificate, so that no record
can be taken for a certified one.

EVERY CALL BYPASSES THE GATEWAY'S RESPONSE CACHE (the plane's own rule, campaign.NO_CACHE); :class:`Calls` counts, on the
requests themselves, how many went out and how many did, for the run's record.

AN ANSWER THAT WAS NOT HEARD IS NOT A DECISION. The plane abstains on a reply it could not read; written down, that would be an
UNSURE nothing re-opens. Such a pair is left open and counted."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import threading
from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from km.claims.adjudication import campaign as C
from km.claims.adjudication import packs as AP
from km.claims.adjudication import verdict as V
from km.claims.adjudication import verifier as F
from km.common import gateway_ledger
from km.common.deadline import client_ceiling_s
from km.common.fanout import run_fanout
from km.common.llm import thinking_kwargs
from km.graph.contract.levers import graph_levers
from km.graph.errors import ContractViolation, ServeRootUnreadable
from km.graph.link import packs as P
from km.graph.link import shape
from km.graph.link.asking import (
    SHORT_SIZE,
    SHORT_SURE,
    Asking,
    SecondLook,
    anchor_units,
    anchors_of,
    lines_to_rows,
    short_answers,
    short_payload,
    short_road,
)
from km.graph.link.cells import certified
from km.graph.link.without_facts import MARK, mark

__all__ = [
    "Answer",
    "Calls",
    "GroupAnswer",
    "Serve",
    "ask",
    "ask_group",
    "configure",
    "scoring_sha",
]

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Serve:
    """The plane as this job will call it. ``roots`` is empty until :meth:`screened` has asked the engines."""

    cfg: C.CampaignConfig
    scoring_sha: str
    strict_json: bool = False
    #: LINKPERF stage 1: the new ways of asking that are on ([graph.link]; km.graph.link.asking). Off: today's plane.
    asking: Asking = Asking()
    #: [graph.link].recheck = "beside": when the re-asks are sent, never what they say: no part of ``scoring_sha``
    beside: bool = False

    @property
    def roots(self) -> Mapping[str, str]:
        return self.cfg.serve_roots_dict()

    def screened(self) -> Serve:
        """INV.03b's door: gives the serve with the STATED roots (R-147-264; campaign.read_serve_roots), or refuses.

        A KNOWN different root refused without dev_mode is the door's ValueError (the configuration's: CHARGED). An
        unreadable or ambiguous root is :class:`~km.graph.errors.ServeRootUnreadable` (choice 17 as ruled, D-2306):
        "could not ask", an uncharged outage. The door itself is unchanged and asked once; only on its refusal are the
        roots read once more to say which of the two it was (a serve that came back in between is charged once, as
        before; one that went away in between is the outage it now is)."""
        try:
            cfg = C.screen_serve(self.cfg)
        except ValueError as exc:
            roots = C.read_serve_roots(self.cfg.endpoints)
            _, unreadable, _ = C.classify_serve_roots(
                self.cfg.endpoints, roots, self.cfg.certified_root
            )
            if unreadable:
                raise ServeRootUnreadable(tuple(map(str, unreadable)), str(exc)) from exc
            raise
        if cfg.uncertified_endpoint:
            _log.warning(
                "link: the engines serve %s, not the certified root; every decision records it (dev_mode)",
                sorted(set(cfg.serve_roots_dict().values())),
            )
        return dataclasses.replace(self, cfg=cfg)

    def config_sha(self, cell: str, engine_root: str) -> str:
        """The recorded configuration sha: the scoring sha itself only for a certified cell on its certified serve."""
        marks: dict[str, Any] = {}
        if self.cfg.uncertified_endpoint:
            marks["uncertified_endpoint"] = self.cfg.uncertified_endpoint
            marks["engine_root"] = engine_root
        if not certified(cell, self.scoring_sha, engine_root):
            marks["uncertified_cell"] = cell
        return _sha({"scoring_sha": self.scoring_sha, **marks}) if marks else self.scoring_sha


def _sha(value: Any) -> str:
    blob = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _prompts(cfg: C.CampaignConfig) -> tuple[str, str, str]:
    """Pass 1, the swapped re-ask and the containment question, as sent ('' = the pass is not configured)."""
    first = P.LINK_PROMPT
    if cfg.prompt_file and not cfg.verifier:
        first = P.for_link(C.read_prompt(cfg.prompt_file))
    second = P.for_link(C.read_prompt(cfg.prompt_file)) if cfg.verifier else ""
    third = P.for_link(C.read_prompt(cfg.hypernym_prompt_file)) if cfg.hypernym_prompt_file else ""
    return first, second, third


def scoring_sha(
    cfg: C.CampaignConfig,
    rules: Mapping[str, str] | None = None,
    *,
    strict_json: bool = False,
    asking: Asking | None = None,
) -> str:
    plain = dataclasses.replace(cfg, uncertified_endpoint="", fence_lifted=())
    # Pin both request templates, not the particular pair ids. This is not a witness-pack rule.
    decoder = {}
    if strict_json:
        decoder["response_format"] = [
            _sha(shape.response_format(["p0"], relation=relation)) for relation in (False, True)
        ]
    return _sha(
        {
            **plain.scoring_config(),
            **decoder,
            "plane": "link",
            "pack": P.WITNESS_VERSION if rules else P.PACK_VERSION,
            **({"link_rules": dict(rules)} if rules else {}),
            "link_prompts": [_sha(p) for p in _prompts(cfg)],
            "replicates": cfg.replicates,
            "batch_size": cfg.batch_size,
            # LINKPERF stage 1: present only while a new way of asking is on, so today's sha is unmoved
            **({"asking": part} if asking and (part := asking.sha_part()) else {}),
        }
    )


def configure(toml: Mapping[str, Any]) -> Serve:
    """[adjudication] and the phase's endpoints as the link stage uses them. No call is made. dev_mode is the ONE permission
    of a known different serve here: --allow-uncertified-endpoint is a named campaign's (1.5.6 D-b)."""
    adj = toml.get("adjudication")
    dev = isinstance(adj, Mapping) and adj.get("dev_mode", False) is True
    cfg = C.CampaignConfig.load(dict(toml), allow_uncertified=dev)
    levers = graph_levers(toml)
    strict = levers.merge_strict_json
    asking = Asking.of(levers)
    if strict and asking.on:
        # the decoder grammar binds a JSON array with a reason; the new asking sends neither: not defined together
        raise ContractViolation(
            "[graph.merge].strict_json and the new ways of asking of [graph.link] are not defined together"
        )
    return Serve(
        cfg,
        scoring_sha(cfg, levers.link_rules(), strict_json=strict, asking=asking),
        strict,
        asking,
        levers.link_recheck == "beside",
    )


class Calls:
    """The stage's client: every call counted, and whether it bypassed the response cache as counted on the request."""

    def __init__(self, llm: Any, *, strict_json: bool = False, relation: bool = False) -> None:
        self._llm = llm
        self._strict_json = strict_json
        self._relation = relation
        self._lock = threading.Lock()
        self.made = 0
        self.uncached = 0

    def generate(self, messages: list[dict], **kw: Any) -> str:
        # packs.build_prompt always renders a JSON array in the user message. Read the
        # actual ids here so a singleton retry never inherits its batch's grammar.
        fmt = None
        if self._strict_json:
            ids = [item["id"] for item in json.loads(messages[-1]["content"])]
            fmt = shape.response_format(ids, relation=self._relation)
            kw["extra_body"] = {**kw["extra_body"], "response_format": fmt}
        cache = (kw.get("extra_body") or {}).get("cache")
        with self._lock:
            self.made += 1
            self.uncached += isinstance(cache, Mapping) and cache.get("no-cache") is True
        raw = self._llm.generate(messages, **kw)
        return shape.checked(raw, fmt) if fmt is not None else raw

    def __getattr__(self, name: str) -> Any:
        return getattr(self._llm, name)

    def record(self) -> dict[str, Any]:
        return {
            "made": self.made,
            "uncached": self.uncached,
            "cache_bypassed": self.made == self.uncached,
        }


@dataclass(frozen=True)
class Answer:
    """What the plane said of one pair. ``verdict`` ``None``: it was not heard."""

    verdict: str | None
    engine_root: str
    #: the replicates and what a guard, a floor or a later pass did, with no text of the model's
    replicates: Mapping[str, Any]


def _verdict(first: V.DecisionRecord, last: V.DecisionRecord, cfg: C.CampaignConfig) -> str:
    """SAME only where every pass confirmed a unanimous, confident one. DIFFERENT where every replicate of the first pass
    said so with the confidence asked: the old plane's floors send such a pair to a person when the names are equal, and
    here nothing waits on a person; kept apart it is either way. Else UNSURE."""
    confident = V.confident_action(
        last, merge_threshold=cfg.merge_threshold, reject_threshold=cfg.reject_threshold
    )
    if confident == V.ACTION_MERGE:
        return "same"
    action, worst, flipped = V.reconcile(first.replicates)
    if action == V.ACTION_REJECT and not flipped and worst is not None:
        return "different" if worst >= cfg.reject_threshold else "unsure"
    return "unsure"


_OFF: Final = Asking()
#: A first-pass record's own note: its second look was not asked, and what the plane read as one is the first (SecondLook).
LOOKED_ONCE: Final = "looked_once"


def _score(llm: Any, batch: list[Any], serve: Serve, endpoint: str, root: str) -> list[Answer]:
    first = _first_look(llm, batch, serve, endpoint)
    return _answers(batch, first, *_ask_again(llm, batch, first, serve, endpoint), serve, root)


def _first_look(llm: Any, batch: list[Any], serve: Serve, endpoint: str) -> list[V.DecisionRecord]:
    cfg = serve.cfg
    # Pass-local adapters keep concurrent questions independent. The job's original
    # Calls still counts every request. No change to the shared campaign or verifier.
    plain = Calls(llm, strict_json=True) if serve.strict_json else llm
    asking = getattr(serve, "asking", _OFF)
    seams = {k: v for k, v in C.seam_kwargs_from_config(cfg).items() if k != "system_prompt"}
    bare = {p.item_id for p in batch if asking.first_without_claims(p)}
    client = asking.client(plain, first=True, bare=bare)
    first = C.score_batch(
        client,
        batch,
        cfg=cfg,
        model=endpoint,
        system_prompt=asking.system_prompt(_prompts(cfg)[0], first=True),
        log=_log.info,
        **seams,
    )
    from km.graph.link.floors import reconcile

    by_id = {p.item_id: p for p in batch}
    out = [reconcile(by_id[r.item_id], r, cfg, seams.get("decide_kwargs") or {}) for r in first]
    if isinstance(client, SecondLook):
        for r in out:
            if r.item_id in client.once:
                r.extra[LOOKED_ONCE] = True
    return out


def _ask_again(
    llm: Any, batch: list[Any], first: Sequence[V.DecisionRecord], serve: Serve, endpoint: str
) -> tuple[Sequence[V.DecisionRecord], set[str]]:
    """The re-asks of the confident merges, one pair a call: (the records as they stand after them, the ids not heard)."""
    cfg = serve.cfg
    plain = Calls(llm, strict_json=True) if serve.strict_json else llm
    asking = getattr(serve, "asking", _OFF)
    _, second_prompt, third_prompt = _prompts(cfg)
    by_id = {p.item_id: p for p in batch}
    last: Sequence[V.DecisionRecord] = first
    unheard = {r.item_id for r in first if any(x.fallback for x in r.replicates)}
    for prompt, file, gate, label, key in (
        (second_prompt, cfg.prompt_file, None, F.OVERRIDE_LABEL, F.VERIFIER_MARKER),
        (
            third_prompt,
            cfg.hypernym_prompt_file,
            _contained,
            F.HYPERNYM_OVERRIDE_LABEL,
            F.HYPERNYM_MARKER,
        ),
    ):
        if not prompt:
            continue
        client = plain
        if serve.strict_json and key == F.HYPERNYM_MARKER:
            client = Calls(llm, strict_json=True, relation=True)
        spared = {
            r.item_id: r
            for r in last
            if key == F.VERIFIER_MARKER
            and asking.spares_the_swap(r, str(by_id[r.item_id].extra.get("cell")))
            # the swapped look is the first to see the claims of such a pair
            and not asking.first_without_claims(by_id[r.item_id])
        }
        res = F.verify_confident_merges(
            asking.client(client, first=False, relation=key == F.HYPERNYM_MARKER),
            [r for r in last if r.item_id not in spared],
            by_id,
            cfg,
            system_prompt=asking.system_prompt(prompt, first=False),
            merge_threshold=cfg.merge_threshold,
            reject_threshold=cfg.reject_threshold,
            model=endpoint,
            log=_log.info,
            prompt_id=C.prompt_id(file),
            gate=gate,
            override_label=label,
            marker_key=key,
        )
        asked = {r.item_id: r for r in res.rewritten_records}
        last = [spared.get(r.item_id) or asked[r.item_id] for r in last]
        unheard |= {
            str(j["item_id"])
            for j in res.reask_journal
            if not j["swapped_replicates"] or any(x["fallback"] for x in j["swapped_replicates"])
        }
    return last, unheard


def _answers(
    batch: list[Any],
    first: Sequence[V.DecisionRecord],
    last: Sequence[V.DecisionRecord],
    unheard: set[str],
    serve: Serve,
    root: str,
) -> list[Answer]:
    cfg, asking = serve.cfg, getattr(serve, "asking", _OFF)
    by_id = {p.item_id: p for p in batch}
    out = []
    for a, z in zip(first, last, strict=True):
        record: dict[str, Any] = {
            "first": [{"answer": r.action, "confidence": r.confidence} for r in a.replicates],
            "override": z.override or None,
            "flip": a.replicate_flip,
        }
        if asking.on:
            record["asking"] = dict(asking.switches)
            if a.extra.get(LOOKED_ONCE):
                record["first"] = record["first"][:1]
        pack = by_id[a.item_id]
        if rules := pack.extra.get("link_rules"):
            evidence = pack.extra["code_evidence"]
            record["route"] = {
                **rules,
                "generators": evidence["found_by"],
                "statement": evidence.get("statement", {}).get("kind"),
                "own": [bool(side.own) for side in (pack.left, pack.right)],
            }
        for key in (F.VERIFIER_MARKER, F.HYPERNYM_MARKER):
            if (z.extra.get(key) or {}).get("reasked"):
                record[key] = {
                    k: z.extra[key][k]
                    for k in ("confirmed", "swapped_action", "swapped_confidence")
                }
        verdict = None if a.item_id in unheard else _verdict(a, z, cfg)
        if verdict == "different" and asking.first_without_claims(pack):
            record[MARK] = mark(pack)
        out.append(Answer(verdict, root, record))
    return out


def _contained(pack: Any) -> bool:
    return pack.names_contained


#: A unit of :func:`_beside`: a batch's first look (``None``), or the re-asks of one of its records.
type _Work = tuple[int, V.DecisionRecord | None]


def _tell(
    on_answers: Callable[[int, list[Answer]], None], at: list[int], got: list[Answer]
) -> None:
    if at == list(range(at[0], at[0] + len(at))):
        on_answers(at[0], got)
    else:  # sides once: a call's packs need not stand side by side
        for i, a in zip(at, got, strict=True):
            on_answers(i, [a])


def _beside(
    llm: Any,
    units: Sequence[tuple[list[int], list[P.LinkPack], str]],
    serve: Serve,
    *,
    width: int,
    on_tick: Callable[[], None] | None,
    on_answers: Callable[[int, list[Answer]], None] | None,
) -> list[list[Answer]]:
    """[graph.link].recheck = "beside" (R-147-275, R-147-341): each confident merge's re-asks are a unit of the fan-out of
    their own, before the batches still waiting. In turn, a batch of eight merges is up to eighteen calls one after another
    in one thread, and a small job, or a round's end, waits for them with the engine empty. The requests are the same."""
    cfg = serve.cfg
    first: dict[int, list[V.DecisionRecord]] = {}
    last: list[dict[str, V.DecisionRecord]] = [{} for _ in units]
    unheard: list[set[str]] = [set() for _ in units]
    done: dict[int, list[Answer]] = {}

    def one(work: _Work) -> tuple[_Work, Any, Any]:
        n, record = work
        _at, batch, endpoint = units[n]
        with gateway_ledger.purpose(gateway_ledger.PURPOSE_GRAPH_LINK):
            if record is not None:
                return work, None, _ask_again(llm, batch, [record], serve, endpoint)
            looked = _first_look(llm, batch, serve, endpoint)
            # the others pass the re-asks without a call, marked as ever
            others = [r for r in looked if not _sure(r, cfg)]
            return work, looked, _ask_again(llm, batch, others, serve, endpoint)

    def more(result: tuple[_Work, Any, Any]) -> list[_Work]:
        (n, record), looked, (after, silent) = result
        if record is None:
            first[n] = looked
        last[n].update((r.item_id, r) for r in after)
        unheard[n] |= silent
        if len(last[n]) == len(first[n]):
            at, batch, endpoint = units[n]
            stand = [last[n][r.item_id] for r in first[n]]
            done[n] = _answers(batch, first[n], stand, unheard[n], serve, serve.roots[endpoint])
            if on_answers is not None:
                _tell(on_answers, at, done[n])
        return [(n, r) for r in looked if _sure(r, cfg)] if record is None else []

    todo: list[_Work] = [(n, None) for n in range(len(units))]
    run_fanout(todo, one, k=width, on_tick=on_tick, thread_name_prefix="km-link", more=more)
    return [done[n] for n in range(len(units))]


def _sure(record: V.DecisionRecord, cfg: C.CampaignConfig) -> bool:
    """A confident merge: what :func:`~km.claims.adjudication.verifier.verify_confident_merges` asks again."""
    return (
        V.confident_action(
            record, merge_threshold=cfg.merge_threshold, reject_threshold=cfg.reject_threshold
        )
        == V.ACTION_MERGE
    )


def ask(
    llm: Any,
    asked: Sequence[P.LinkPack],
    serve: Serve,
    *,
    width: int,
    on_tick: Callable[[], None] | None = None,
    retry_indices: Sequence[int] | None = None,
    on_answers: Callable[[int, list[Answer]], None] | None = None,
) -> list[Answer]:
    """One answer per pack (or per retry index, alone on its first batch's endpoint), in order. Up to ``width`` batches at
    once over the phase's endpoints; an outage propagates to the job, which is then queued again without a charge
    (km.orchestrator.outage). ``on_answers``: told of each batch's answers as they come, on the CALLING thread, with the
    place of the first in ``asked`` (OI-1368); they are the returned ones, early."""
    endpoints = list(serve.roots)
    if not endpoints:
        raise ValueError("the serve was not screened (INV.03b)")
    size = serve.cfg.batch_size
    # a stand-in serve without the field asks as today
    asking = getattr(serve, "asking", _OFF)
    # Keep the original batch assignment even if only the last item needs a retry.
    if retry_indices is not None:
        groups = [([i], i // size) for i in retry_indices]
    elif asking.sides_once:
        # B6: an anchor's candidates in one call where they fit; the answers go back in the order of the packs
        sides = [(p.left.facts.entity_id, p.right.facts.entity_id) for p in asked]
        groups = [(g, n) for n, g in enumerate(anchor_units(anchors_of(sides), size))]
    else:
        whole = range(len(asked))
        groups = [(list(whole[i : i + size]), i // size) for i in whole[::size]]
    units = [(at, [asked[i] for i in at], endpoints[n % len(endpoints)]) for at, n in groups]
    # filled by the threads, emptied by this one
    came: deque[tuple[list[int], list[Answer]]] = deque()

    def one(unit: tuple[list[int], list[P.LinkPack], str]) -> list[Answer]:
        at, batch, endpoint = unit
        with gateway_ledger.purpose(gateway_ledger.PURPOSE_GRAPH_LINK):
            got = _score(llm, batch, serve, endpoint, serve.roots[endpoint])
        if on_answers is not None:
            came.append((at, got))
        return got

    def tick() -> None:
        if on_tick is not None:
            on_tick()
        while on_answers is not None and came:
            _tell(on_answers, *came.popleft())

    if getattr(serve, "beside", False):
        parts = _beside(llm, units, serve, width=width, on_tick=on_tick, on_answers=on_answers)
    else:
        parts = run_fanout(units, one, k=width, on_tick=tick, thread_name_prefix="km-link")
    answers = [a for part in parts for a in part]
    if retry_indices is not None:
        return answers
    placed = dict(zip((i for at, _n in groups for i in at), answers, strict=True))
    return [placed[i] for i in range(len(asked))]


def ask_short(
    llm: Any,
    packs: Sequence[P.LinkPack],
    serve: Serve,
    *,
    width: int,
    on_tick: Callable[[], None] | None = None,
) -> dict[int, Answer]:
    """[graph.link].short = "vectors" (R-147-341): {place in ``packs``: the answer} of the pairs the short first question sets
    aside. Each pair that may take the short road is asked it once, :data:`~km.graph.link.asking.SHORT_SIZE` a request; a
    sure "different" ends it, and every other pair, one that was not heard too, is not here: the full question is its own.

    THE VERDICT IS "unsure", never "different": it was given on a glance, so nothing may rest on it. No DIFFERENT is recorded
    under the two names (V-DIFF) and no other pair is closed by it. A document that proposes the pair asks it afresh; the reads
    of the OPEN pairs leave it closed (:meth:`km.graph.link.plan._Run.leave_aside`). The mark
    ``short`` says what the model said."""
    asking = serve.asking
    items = {
        i: p.as_model_json(payload_variant=serve.cfg.payload_variant) for i, p in enumerate(packs)
    }
    road = [i for i, item in items.items() if short_road(item)]
    endpoints = list(serve.roots)
    units = [
        (road[n : n + SHORT_SIZE], endpoints[k % len(endpoints)])
        for k, n in enumerate(range(0, len(road), SHORT_SIZE))
    ]

    def one(unit: tuple[list[int], str]) -> dict[int, Answer]:
        at, endpoint = unit
        messages = [
            {"role": "system", "content": asking.short_text},
            {"role": "user", "content": short_payload([items[i] for i in at])},
        ]
        with gateway_ledger.purpose(gateway_ledger.PURPOSE_GRAPH_LINK):
            raw = llm.generate(
                messages,
                model=endpoint,
                max_tokens=40 * len(at),
                temperature=0.0,
                extra_body={**C.NO_CACHE, **thinking_kwargs(False)},
                read_timeout_s=client_ceiling_s(),
            )
        return {
            at[n]: Answer(
                "unsure",
                serve.roots[endpoint],
                {
                    "short": {"answer": "different", "confidence": sure},
                    "asking": dict(asking.switches),
                },
            )
            for n, sure in short_answers(raw, len(at)).items()
            if sure >= SHORT_SURE
        }

    parts = run_fanout(units, one, k=width, on_tick=on_tick, thread_name_prefix="km-link")
    return {i: a for part in parts for i, a in part.items()}


@dataclass(frozen=True)
class GroupAnswer:
    """One group confirmation (B5). ``confirmed`` ``None``: a look was not heard (the group falls back, as unconfirmed)."""

    confirmed: bool | None
    engine_root: str
    #: what each look said of each record, with no text of the model's
    record: Mapping[str, Any]


def group_payload(
    sides: Sequence[P.LinkSidePack], order: Sequence[int], cfg: C.CampaignConfig
) -> tuple[list[str], dict[str, Any]]:
    """One look's group question: the records in ``order`` under fresh labels (m0, m1, ...), each with the code's own
    fragment flag, and the COMPUTED block of every pair of records (the plane's own feature block, named by the two
    labels; its pair-relative fragment field is carried on the records instead)."""
    ids = [f"m{k}" for k in range(len(order))]
    records = [P.member_json(ids[k], sides[i]) for k, i in enumerate(order)]
    features = []
    for a in range(len(order)):
        for b in range(a + 1, len(order)):
            pair = P.LinkPack("f", sides[order[a]], sides[order[b]], extra={"code_evidence": {}})
            f = dict(pair.as_model_json(payload_variant=cfg.payload_variant)["features"])
            f.pop("fragment_name", None)
            features.append({"records": [ids[a], ids[b]], **f})
    return ids, {"records": records, "features": features}


def ask_group(
    llm: Any,
    sides: Sequence[P.LinkSidePack],
    serve: Serve,
    endpoint: str,
    *,
    shape: str = "star",
    causes: Counter[str] | None = None,
) -> GroupAnswer:
    """B5: ONE question about a group of wholes, asked ``replicates`` times, one look after the other: is each record the
    same thing as every other? Every second look shows the records in REVERSED order under fresh labels (the group's
    swap: an independent presentation; with prefix caching it pays its prompt work in full). Confirmed only if every
    record is a heard, confident MERGE in every look (the plane's own reading of a row,
    km.claims.adjudication.packs.replicate_from_row). Every call bypasses the response cache."""
    cfg, asking = serve.cfg, serve.asking
    n = len(sides)
    looks: list[list[V.ReplicateVerdict]] = []
    orders: list[str] = []
    for look in range(cfg.replicates):
        order = list(range(n)) if look % 2 == 0 else list(reversed(range(n)))
        orders.append("forward" if look % 2 == 0 else "reversed")
        ids, payload = group_payload(sides, order, cfg)
        user = (
            json.dumps(_compact_group(payload), ensure_ascii=False, separators=(",", ":"))
            if asking.compact_pack
            else json.dumps(payload, ensure_ascii=False, indent=1)
        )
        raw = llm.generate(
            [
                {"role": "system", "content": asking.group_system_prompt()},
                {"role": "user", "content": user},
            ],
            model=endpoint,
            max_tokens=4096,
            temperature=0.0,
            extra_body={**C.NO_CACHE, **thinking_kwargs(False)},
            read_timeout_s=client_ceiling_s(),
        )
        if asking.compact_reply:
            raw = json.dumps(lines_to_rows(raw, ids, causes=causes))
        rows = AP.parse_batch_decisions(raw, ids).rows
        said = {i: AP.replicate_from_row(rows.get(ids[k])) for k, i in enumerate(order)}
        looks.append([said[i] for i in range(n)])
    heard = all(not r.fallback for look in looks for r in look)
    sure = all(
        r.action == V.ACTION_MERGE
        and r.confidence is not None
        and r.confidence >= cfg.merge_threshold
        for look in looks
        for r in look
    )
    record = {
        "group": {
            "members": n,
            "shape": shape,
            "orders": orders,
            # by record, in the group's own order whatever the look's
            "looks": [
                [{"answer": r.action, "confidence": r.confidence} for r in look] for look in looks
            ],
        },
        "asking": dict(asking.switches),
    }
    return GroupAnswer(sure if heard else None, serve.roots[endpoint], record)


def _compact_group(payload: Mapping[str, Any]) -> Any:
    """B3 on a group question: the same evidence with a short label a document and a word for an empty field."""
    from km.graph.link.asking import _label_documents, _say_empty

    return _say_empty(_label_documents(payload, {}))


class _SureMerge:
    """A stand-in engine for :func:`group_guard`: a sure MERGE for every id, so only the code's own floors can say no."""

    def generate(self, messages: list[dict], **_kw: Any) -> str:
        ids = [item["id"] for item in json.loads(messages[-1]["content"])]
        return json.dumps([{"id": i, "verdict": V.ACTION_MERGE, "confidence": 1.0} for i in ids])


def group_guard(pack: P.LinkPack, serve: Serve) -> str | None:
    """B5's guard on ONE pair a confirmed group would answer (INV.04): the code's own merge floors (the plane's batch
    scorer with every look a sure MERGE, then the link's own floor reading), and the containment shape the hypernym re-ask
    must hear itself. ``None``: nothing stands against answering it from the group; else the label of what does, and the
    pair is asked as today. No call is made."""
    cfg = serve.cfg
    if cfg.hypernym_prompt_file and _contained(pack):
        return "containment"
    seams = {k: v for k, v in C.seam_kwargs_from_config(cfg).items() if k != "system_prompt"}
    first = C.score_batch(
        _SureMerge(),
        [pack],
        cfg=cfg,
        model="group-guard",
        read_timeout_s=1.0,
        log=lambda _m: None,
        **seams,
    )
    from km.graph.link.floors import reconcile

    record = reconcile(pack, first[0], cfg, seams.get("decide_kwargs") or {})
    confident = V.confident_action(
        record, merge_threshold=cfg.merge_threshold, reject_threshold=cfg.reject_threshold
    )
    return None if confident == V.ACTION_MERGE else (record.override or "floor")


#: Widest fan-out of one job (km.common.bounded_run.default_width reads the engines' own caps below it): the ruled cap of
#: km-extract-1 (R-147-180). It is no part of ``scoring_sha``: the answers come back in the order of the packs at any width.
MAX_WIDTH: Final = 32
