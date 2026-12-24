"""The S1 LABEL ROUND, staging side: a fork of the OI-744 L1 relevance kit (card section 4).

Reused, imported, never copied: the kit's render (oi341x_labelkit.render, pass-1 fields only), its label-id mint and
round-robin deal (oi341_shards), the byte budget and its pre-flight (gradekit.shard_budget), the kit's pass-1 prompt
text (l1_kit.PROMPT_HEAD / PROMPT_BODY / PROMPT_TAIL, loaded from its tracked path; only the sentence naming the round
is replaced, and a moved sentence refuses) and the kit's planted-passage floor (oi341_gold_fold, 0.70).

What the fork changes, as the card registers:
  TWO BLIND READS of every pair by different reader lanes (the kit read each pair once and audited it): read slots 1
    and 2 are separate waves, each shard its own agent, each read with its own label ids, its own neutral question
    and passage ids and its own seeded order. A reader sees the question and the passage; never the set, the arm, the
    score, the question's style, the real ids or the other read.
  THIRD READS only where reads 1 and 2 split on relevant / not relevant (slot 3, fresh readers).
  RE-ISSUES: a read with no grade is re-issued ONCE to a fresh reader (issue 1). A lane under the planted floor
    makes kit_ok false; its repair re-reads it once, whole, by a fresh reader (the kit's rescue: issue "k", scope
    "repair", staged only when asked).
  PLANTED PASSAGES. The kit's planted items were wrong labels for its pass-2 auditors; a two-read round has no pass
    2. Here a planted passage is the kit's own pass-1 NEGATIVE: a passage of ANOTHER question, from a document that
    this question's pool and arms never reached (and, where one exists, from a question whose documents do not
    overlap this one's at all). A reader CATCHES it by grading it under 2. 5 % of a wave, at least 8 a lane (on 8,
    two misses still read 0.75); ids minted like any other; placed by the same seeded hash as every other record
    (the kit put its planted items first in a shard; here that would measure the head of a shard only); never
    scored.
  NEUTRAL NAMES. A wave's name, its shard ids and its paths are a random token: the read slot and the issue (a
    first read, a re-issue, a third read, a rescue) are in the local-only registry only, so no reader can tell that
    its shard holds split pairs.

Nothing here reads a label. Staging refuses before the PREREG tag exists (EVAL.14)."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import oi341_gold_fold as GF
import oi341_shards as OS
from gradekit import shard_budget as SB
from oi341x_labelkit import render

from . import pins, stagekit
from .pins import Refused

SEED = "oi791a-s1/labels/v1"
L1_KIT = "eval/reports/session-136/lanes/g3l1/kit/l1_kit.py"
PLANTED_SHARE = 0.05  # cost.py PLANTED (checked against it by the kit's test)
MIN_PLANTED = (
    8  # a lane's catch rate is read on at least this many: two misses on 8 still read 0.75
)
PLANTED_FLOOR = GF.DEFAULT_CATCH_RATE_FLOOR
CANARY_QUESTIONS = {"DOC": 6, "SUBJ": 6}
#: READER-CANARY SHARD PARITY (D-1011). The label canary measures the readers' billed multiple m, which depends on the
#: shard's size, so its shards are cut at the MAIN read's shard size: the mean shard the kit cuts for every planned
#: pair of one slot at the same budget (`shard_target`). The canary starts from CANARY_QUESTIONS (the first in the
#: manifest's order) and is extended in that order until its pairs fill whole shards of that size; a canary shard more
#: than CANARY_PARITY off the target REFUSES (an under-size canary would measure another shape: its m would not
#: transfer to S1).
CANARY_PARITY = 0.15
PROMPT_RESERVE = 4_000
KIT_FIRST = "You are ONE {role} lane (lane {lane}) for the OI-744 tier-3 reading's L1 relevance-label round (owner R-136-71).\n"
S1_FIRST = (
    "You are ONE {role} lane (lane {lane}) for the S1 passage read of OI-791 (a), a relevance-label round "
    "(CARD-OI791A-S1; owner R-145-20).\n"
)
READ_FIELDS = (
    "label_id",
    "qid",
    "query",
    "query_language",
    "chunk_id",
    "doc",
    "source_type",
    "chunk_language",
    "text",
)


def h(*parts: str) -> str:
    return hashlib.sha256("|".join((SEED, *parts)).encode()).hexdigest()


#: what the LABEL steps run from (staging, fold, scoring): at a label step these must be byte-equal to the PREREG
#: tag's tree. Kept to what those steps load, so that an unrelated merge elsewhere in a shared checkout cannot stop a
#: round: the kit, the card's files, the label kit's tools and the shard budget. NOT covered, and frozen another way:
#: what only the pre-tag steps use (claimvalue, d3cap and km.retrieval build the pack and the sets, which the tag pins
#: by their manifests) and the files pins.PINS holds by sha256 (l1_kit, a1rf_kit, round_audit, rater_kit, the rubrics).
TAGGED_PATHS = (
    "eval/tools/oi791s1",
    f"{pins.CARD_REL}",
    "eval/tools/oi341_quote_match.py",
    "eval/tools/oi341x_labelkit.py",
    "eval/tools/oi341_shards.py",
    "eval/tools/oi341_gold_fold.py",
    "eval/tools/oi341x_prepass.py",  # imported at module top by oi341x_labelkit and oi341_gold_fold
    "eval/tools/oi341_subject_draw.py",  # the same
    "eval/tools/gradekit",
)


def require_tag(tag: str, files: Sequence[Path] = (), *, repo: Path | None = None) -> None:
    """No label step runs before the PREREG tag (EVAL.14; card stage 3). The tag exists and holds this card at its
    pinned sha; the code the round runs from (TAGGED_PATHS) is byte-equal to the tag's tree; and each of ``files``
    (the pack manifest and the planned set manifests) is the tag's own copy."""
    repo = (repo or pins.REPO).resolve()

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)

    r = git("show", f"refs/tags/{tag}:{pins.CARD}")
    if r.returncode != 0:
        raise Refused(
            f"PREREG tag {tag!r} does not exist or does not hold the card: no label step before the tag"
        )
    if pins.sha_bytes(r.stdout) != pins.PINS[pins.CARD]:
        raise Refused(f"the card at tag {tag!r} is not the pinned card")
    if git("diff", "--quiet", f"refs/tags/{tag}", "--", *TAGGED_PATHS).returncode != 0:
        raise Refused(
            f"the kit or a tool it imports differs from tag {tag!r}: run the round from the tagged tree"
        )
    for f in files:
        f = Path(f).resolve()
        if repo not in f.parents:
            raise Refused(f"{f.name} is outside the checkout: the tag cannot hold it")
        r = git("show", f"refs/tags/{tag}:{f.relative_to(repo).as_posix()}")
        if r.returncode != 0 or not f.is_file() or r.stdout != f.read_bytes():
            raise Refused(
                f"{f.name} is not the copy tag {tag!r} pins (card stage 3: both manifests)"
            )


def load_sets(set_dirs: Sequence[Path]) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """The items and per-question documents of one or more frozen set directories, checked against their manifests."""
    items: list[dict[str, Any]] = []
    docs: dict[str, list[str]] = {}
    for d in set_dirs:
        d = Path(d).resolve()
        man = json.loads((d / "set-manifest.json").read_text(encoding="utf-8"))
        ip, dp = d / "local-only" / "items.jsonl", d / "local-only" / "question-docs.json"
        if (
            pins.sha_file(ip) != man["items_sha256"]
            or pins.sha_file(dp) != man["question_docs_sha256"]
        ):
            raise Refused(f"{d.name}: the items are not the set manifest's")
        if man["card_sha256"] != pins.PINS[pins.CARD]:
            raise Refused(f"{d.name}: the sets were built under another card")
        items += pins.read_jsonl(ip)
        docs.update(json.loads(dp.read_text(encoding="utf-8")))
    if len({(i["qid"], i["pid"]) for i in items}) != len(items):
        raise Refused("one pair occurs in two set directories")
    return items, docs


def set_shas(set_dirs: Sequence[Path]) -> list[str]:
    """The sha256 of each set directory's manifest: what a reader stage record names as the sets it was cut from."""
    return sorted(pins.sha_file(Path(d).resolve() / "set-manifest.json") for d in set_dirs)


def _usable(budget: int) -> int:
    return budget - pins.pinned(pins.RUBRIC_READ).stat().st_size - PROMPT_RESERVE


def _sizes_by_q(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Rendered reader-record bytes of every planned pair, summed by question (ids are fixed-length, so any nonce)."""
    nonce = OS.shard_nonce()
    out: dict[str, int] = {}
    for i in items:
        if i["scope"] != "planned":
            continue
        u = {"qid": i["qid"], "pid": i["pid"], "host": i, "item": i}
        out[i["qid"]] = (
            out.get(i["qid"], 0)
            + len(render([reader_record(u, nonce, "size")], "pass1").encode())
            + 1
        )
    return out


def _with_planted(body: float, n_units: int, lanes: int) -> float:
    """A wave's bytes with its planted passages (planted records sized as the wave's mean record)."""
    n_planted = max(math.ceil(PLANTED_SHARE * n_units), MIN_PLANTED * lanes)
    return body * (1 + n_planted / n_units) if n_units else 0.0


def shard_target(items: Sequence[Mapping[str, Any]], budget: int = SB.BYTE_BUDGET) -> float:
    """The mean bytes of a shard the main read cuts in one slot at ``budget``: every planned pair plus its planted
    passages over the kit's lane count (stage_wave's own formula)."""
    by_q = _sizes_by_q(items)
    body = float(sum(by_q.values()))
    n = sum(1 for i in items if i["scope"] == "planned")
    if not n:
        raise Refused("no planned pair: no main shard size to match")
    lanes = max(1, math.ceil(body * (1 + 2 * PLANTED_SHARE) / _usable(budget)))
    return _with_planted(body, n, lanes) / lanes


def canary_select(
    items: Sequence[Mapping[str, Any]],
    budget: int = SB.BYTE_BUDGET,
    exclude: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """THE READER CANARY at shard parity: {qids, lanes, target, per_shard}. Starts from the first CANARY_QUESTIONS
    of each style not in ``exclude`` (questions an earlier canary staged), then adds the next question of the style
    under its planned share, in the manifest's order, while the wave stays within ``lanes`` shards of the target.
    Refuses when the shards it would cut are more than CANARY_PARITY off the main read's shard size."""
    target = shard_target(items, budget)
    by_q = _sizes_by_q(items)
    n_q = {q: 0 for q in by_q}
    for i in items:
        if i["scope"] == "planned":
            n_q[i["qid"]] += 1
    order: dict[str, list[str]] = {}
    for stratum in CANARY_QUESTIONS:
        order[stratum] = [
            q
            for q in dict.fromkeys(
                i["qid"] for i in items if i["stratum"] == stratum and i["scope"] == "planned"
            )
            if q not in exclude
        ]
    share = {s: len(v) for s, v in order.items()}
    picked: dict[str, list[str]] = {}
    for stratum, k in CANARY_QUESTIONS.items():
        if len(order[stratum]) < k:
            raise Refused(
                f"the planned pack holds under {k} {stratum} questions not yet in a canary"
            )
        picked[stratum] = order[stratum][:k]

    def wave(qs: Sequence[str], lanes: int) -> float:
        return _with_planted(float(sum(by_q[q] for q in qs)), sum(n_q[q] for q in qs), lanes)

    qs = [q for v in picked.values() for q in v]
    lanes = max(1, math.ceil(wave(qs, 1) / target))
    while True:
        under = min(
            (s for s in order if len(picked[s]) < len(order[s])),
            key=lambda s: (len(picked[s]) / max(1, share[s]), list(order).index(s)),
            default=None,
        )
        if under is None:
            break
        nxt = order[under][len(picked[under])]
        if wave([*qs, nxt], lanes) > lanes * target:
            break
        picked[under].append(nxt)
        qs.append(nxt)
    per = wave(qs, lanes) / lanes
    if abs(per / target - 1) > CANARY_PARITY:
        raise Refused(
            f"the reader canary would cut {lanes} shards of about {per:,.0f} bytes against the main read's "
            f"{target:,.0f} ({per / target:.2f} of it; parity {CANARY_PARITY}): its m would not transfer to S1"
        )
    return {"qids": qs, "lanes": lanes, "target": target, "per_shard": per,
            "by_stratum": {s: len(v) for s, v in picked.items()}}  # fmt: skip


def canary_staged_qids(run: Path) -> list[str]:
    """The questions every staged reader-canary wave reads (the canary's fold reads these, whatever its size)."""
    waves = {
        r["wave"] for r in stagekit.stage_records(run) if r["role"] == "reader" and r.get("canary")
    }
    return list(
        dict.fromkeys(
            row["qid"]
            for reg in registries(run)
            if reg["wave"] in waves
            for rows in reg["shards"].values()
            for row in rows
            if not row["planted"]
        )
    )


def canary_qids(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """The label canary's questions: the first 6 DOC and 6 SUBJ of the planned pack, in the manifest's order."""
    out: list[str] = []
    for stratum, n in CANARY_QUESTIONS.items():
        seen = list(
            dict.fromkeys(
                i["qid"] for i in items if i["stratum"] == stratum and i["scope"] == "planned"
            )
        )
        if len(seen) < n:
            raise Refused(f"the planned pack holds under {n} {stratum} questions")
        out += seen[:n]
    return out


def plant(
    hosts: Sequence[str],
    items: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Sequence[str]],
    n: int,
    tag: str,
) -> list[dict[str, Any]]:
    """``n`` planted units for a wave: (host question, a passage of another question it never reached). Seeded."""
    by_q: dict[str, list[Mapping[str, Any]]] = {}
    for i in items:
        by_q.setdefault(i["qid"], []).append(i)
    order = sorted(set(hosts), key=lambda q: h(tag, "host", q))
    if not order:
        return []
    out: list[dict[str, Any]] = []
    used: set[tuple[str, str]] = set()
    turn = 0
    while len(out) < n and turn < 50 * max(1, len(order)):
        q = order[turn % len(order)]
        turn += 1
        mine = set(docs.get(q, ()))
        cands = [
            (bool(mine & set(docs.get(i["qid"], ()))), h(tag, "src", q, i["qid"], i["pid"]), i)
            for i in items
            if i["qid"] != q
            and i.get("doc_id")
            and i["doc_id"] not in mine
            and (q, i["pid"]) not in used
        ]
        if not cands:
            continue
        _overlap, _k, src = min(cands, key=lambda c: (c[0], c[1]))
        used.add((q, src["pid"]))
        host = by_q[q][0]
        out.append(
            {
                "qid": q,
                "pid": src["pid"],
                "planted": True,
                "src_qid": src["qid"],
                "host": host,
                "item": src,
            }
        )
    if len(out) < n:
        raise Refused(f"only {len(out)} of {n} planted passages could be built")
    return out


def reader_record(unit: Mapping[str, Any], nonce: str, tag: str) -> dict[str, Any]:
    """What a reader sees of one unit. The ids are minted per read: nothing links read 1 to read 2 or names a style."""
    host, item = unit["host"], unit["item"]
    qid, pid = str(unit["qid"]), str(unit["pid"])
    rec = {
        "label_id": OS.mint_label_id(
            qid, pid, salt=f"{nonce}|{tag}|{int(bool(unit.get('planted')))}"
        ),
        "qid": "q-" + h(nonce, tag, "q", qid)[:12],
        "query": host["question"],
        "query_language": host.get("query_language") or "en",
        "chunk_id": "p-" + h(nonce, tag, "p", qid, pid)[:12],
        "doc": item.get("doc"),
        "source_type": item.get("source_type"),
        "chunk_language": item.get("chunk_language"),
        "text": item["text"],
    }
    return {k: rec[k] for k in READ_FIELDS if rec[k] is not None}


def prompt_text(shard_id: str, n: int, rubric: Path, render_p: Path, out_p: Path) -> str:
    """The kit's pass-1 prompt with ONE sentence replaced (the round named); every other byte is the kit's."""
    kit = pins.load(L1_KIT, "l1_kit")
    if not kit.PROMPT_HEAD.startswith(KIT_FIRST):
        raise Refused("l1_kit.PROMPT_HEAD's first sentence moved: re-review the S1 header patch")
    head = S1_FIRST + kit.PROMPT_HEAD[len(KIT_FIRST) :]
    return (
        head.format(
            role=kit.ROLE["pass1"],
            lane=shard_id,
            rubric=rubric,
            rubric_sha=pins.PINS[pins.RUBRIC_READ],
            render=render_p,
            n=n,
        )
        + kit.PROMPT_BODY["pass1"].format(out1=out_p, out2="")
        + kit.PROMPT_TAIL.format(counts=kit.COUNTS["pass1"])
    )


def deal(
    units: Sequence[Mapping[str, Any]],
    planted: Sequence[Mapping[str, Any]],
    nonce: str,
    tag: str,
    lanes: int,
) -> list[list[tuple[Mapping[str, Any], dict[str, Any]]]]:
    """Pairs and planted passages dealt round-robin (each in its seeded order) into ``lanes`` shards; inside a shard
    the records go by a seeded hash of their label id, so nothing is grouped by set, arm, question or kind."""
    key = lambda u: h(tag, "order", str(u["qid"]), str(u["pid"]))  # noqa: E731
    out: list[list[tuple[Mapping[str, Any], dict[str, Any]]]] = [[] for _ in range(lanes)]
    for group in (sorted(units, key=key), sorted(planted, key=key)):
        for i, bucket in enumerate(OS.shard([dict(u) for u in group], lanes)):
            out[i] += [(u, reader_record(u, nonce, tag)) for u in bucket]
    for b in out:
        b.sort(key=lambda ur: h(tag, "lane", ur[1]["label_id"]))
    return [b for b in out if b]


def stage_wave(
    run: Path,
    slot: int,
    issue: str,
    units: Sequence[Mapping[str, Any]],
    items: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Sequence[str]],
    scope: str,
    *,
    rescue_of: str | None = None,
    canary: bool = False,
    set_manifests: Sequence[str] = (),
    budget: int = SB.BYTE_BUDGET,
    lanes_at: int | None = None,
    parity_target: float | None = None,
) -> dict[str, Any]:
    """Stage one reader wave. ``lanes_at`` / ``parity_target`` (the reader canary): cut exactly that many shards and
    refuse any shard more than CANARY_PARITY off ``parity_target`` bytes. ``units``: [{qid, pid, host, item}] (host = any item of the question). The stage
    record (what the meter reads) holds no slot and no issue; the registry does. Returns the stage record with the
    registry's slot, issue and rescue_of added for the caller."""
    run = run.resolve()
    if not units:
        raise Refused("no pair to read")
    nonce = OS.shard_nonce()
    wave = (
        "r" + h(nonce, "wave")[:8]
    )  # neutral: nothing in a name or a path tells the slot or the issue
    reg_p = pins.local_only(run / "local-only" / "registry" / f"{wave}.json")
    if reg_p.exists():
        raise Refused(f"wave {wave} is already staged")
    tag = f"{wave}|slot{slot}"
    rubric_b = pins.pinned(pins.RUBRIC_READ).stat().st_size
    usable = budget - rubric_b - PROMPT_RESERVE
    size = lambda rec: len(render([rec], "pass1").encode("utf-8")) + 1  # noqa: E731
    probe = [reader_record(u, nonce, tag) for u in units]
    lanes = lanes_at or max(
        1, math.ceil(sum(size(r) for r in probe) * (1 + 2 * PLANTED_SHARE) / usable)
    )
    while True:
        n_planted = max(math.ceil(PLANTED_SHARE * len(units)), MIN_PLANTED * lanes)
        planted = plant([u["qid"] for u in units], items, docs, n_planted, tag)
        buckets = deal(units, planted, nonce, tag, lanes)
        if all(sum(size(r) for _u, r in b) <= usable for b in buckets):
            break
        if lanes_at:
            raise Refused(f"the canary's {lanes_at} shards do not fit the byte budget {budget}")
        lanes += 1
        if lanes > len(units):
            raise Refused("no lane count fits the byte budget")
    shards, registry = [], {}
    planted_ids: set[str] = set()
    for i, b in enumerate(buckets, 1):
        sid = f"{wave}-{i:02d}"
        recs = [r for _u, r in b]
        shards.append({"shard_id": sid, "render": render(recs, "pass1"), "records": len(recs)})
        registry[sid] = [
            {
                "label_id": r["label_id"],
                "qid": u["qid"],
                "pid": u["pid"],
                "planted": bool(u.get("planted")),
                **({"src_qid": u["src_qid"]} if u.get("planted") else {}),
            }
            for u, r in b
        ]
        planted_ids |= {r["label_id"] for u, r in b if u.get("planted")}
    ids = [row["label_id"] for rows in registry.values() for row in rows]
    if len(set(ids)) != len(ids):
        raise Refused("label id collision")
    # the kit's pre-flight (gradekit.shard_budget, R-136-69) for the bytes; its planted-first rule is not asked: here
    # planted records are placed like every other record (see the module doc)
    problems = SB.preflight(
        {
            sh["shard_id"]: [render([r], "pass1").encode("utf-8") for _u, r in b]
            for sh, b in zip(shards, buckets, strict=True)
        },
        lambda _block: False,
        fixed=rubric_b + PROMPT_RESERVE,
        budget=budget,
        unit_cap=SB.UNIT_CAP,
        min_canaries=0,
    )
    if problems:
        raise Refused("shard pre-flight: " + "; ".join(problems))
    thin = [
        sh["shard_id"]
        for sh, b in zip(shards, buckets, strict=True)
        if sum(bool(u.get("planted")) for u, _r in b) < MIN_PLANTED
    ]
    if thin:
        raise Refused(f"{len(thin)} shards hold under {MIN_PLANTED} planted passages")
    if parity_target:
        off = [
            (sh["shard_id"], len(sh["render"].encode("utf-8")))
            for sh in shards
            if abs(len(sh["render"].encode("utf-8")) / parity_target - 1) > CANARY_PARITY
        ]
        if off:
            raise Refused(
                f"{len(off)} canary shards are more than {CANARY_PARITY} off the main read's shard size "
                f"{parity_target:,.0f} bytes (first: {off[0][0]}, {off[0][1]:,} bytes): the canary's m would not "
                "transfer to S1"
            )
    rec = stagekit.stage(
        run,
        wave,
        "reader",
        scope,
        shards,
        prompt_text,
        pins.RUBRIC_READ,
        budget=budget,
        extra={
            "pairs": len(units),
            "planted": len(planted),
            "canary": canary,
            "budget": budget,
            # the frozen sets this wave was cut from: the spend meter refuses to count from any other
            "set_manifests": sorted(set_manifests),
        },
    )
    pins.excl_write(
        reg_p,
        json.dumps(
            {
                "wave": wave,
                "slot": slot,
                "issue": issue,
                "rescue_of": rescue_of,
                "scope": scope,
                "shards": registry,
            },
            sort_keys=True,
        ),
    )
    return {**rec, "slot": slot, "issue": issue, "rescue_of": rescue_of}


def registries(run: Path) -> list[dict[str, Any]]:
    d = run.resolve() / "local-only" / "registry"
    return (
        [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.json"))]
        if d.is_dir()
        else []
    )


def units_of(
    pairs: Sequence[tuple[str, str]], items: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    by_pair = {(i["qid"], i["pid"]): i for i in items}
    return [
        {"qid": q, "pid": p, "host": by_pair[(q, p)], "item": by_pair[(q, p)]} for q, p in pairs
    ]


def stage_reads(
    run: Path,
    items: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Sequence[str]],
    select: str,
    set_manifests: Sequence[str] = (),
    budget: int = SB.BYTE_BUDGET,
) -> list[dict[str, Any]]:
    """`canary`: both reads of a reader canary at shard parity (`canary_select`): its questions are the first not yet
    in a canary, its shards cut at the main read's shard size at ``budget``. A second canary at another budget (the
    ~160 KB point) therefore reads OTHER questions. `all`: both reads of every pair not yet staged in its slot, one
    wave per scope, at the kit's budget. Returns the stage records."""
    if select not in ("canary", "all"):
        raise Refused(f"unknown selection {select!r}")
    if budget > SB.BYTE_BUDGET or budget <= 0:
        raise Refused(f"a reader budget is at most the kit's {SB.BYTE_BUDGET:,} bytes")
    if select == "all" and budget != SB.BYTE_BUDGET:
        raise Refused(
            "the main read is staged at the kit's budget; another budget is for a canary only"
        )
    regs = registries(run)
    pick = None
    if select == "canary":
        in_canary = {
            row["qid"]
            for reg in regs
            for rows in reg["shards"].values()
            for row in rows
            if not row["planted"]
        }
        pick = canary_select(items, budget, frozenset(in_canary))
    out: list[dict[str, Any]] = []
    for slot in (1, 2):
        staged = {
            (row["qid"], row["pid"])
            for reg in regs
            if reg["slot"] == slot and reg["issue"] == "0"
            for rows in reg["shards"].values()
            for row in rows
            if not row["planted"]
        }
        keep = set(pick["qids"]) if pick else None
        for scope in dict.fromkeys(i["scope"] for i in items):
            pairs = [
                (i["qid"], i["pid"])
                for i in items
                if i["scope"] == scope
                and (i["qid"], i["pid"]) not in staged
                and (keep is None or i["qid"] in keep)
            ]
            if pairs:
                out.append(
                    stage_wave(
                        run,
                        slot,
                        "0",
                        units_of(pairs, items),
                        items,
                        docs,
                        scope,
                        canary=select == "canary",
                        set_manifests=set_manifests,
                        budget=budget,
                        lanes_at=pick["lanes"] if pick else None,
                        parity_target=pick["target"] if pick else None,
                    )
                )
    if not out:
        raise Refused("every pair is already staged in both read slots")
    if pick:
        for rec in out:
            rec["canary_select"] = {
                k: pick[k] for k in ("lanes", "target", "per_shard", "by_stratum")
            }
    return out
