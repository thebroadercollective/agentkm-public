"""The merging pack's pairs as the graph link stage asks them (OI-1361): production's own packs, labelled
afresh.

    PYTHONPATH=.:../src KM_DATABASE_URL=<a km_test lane database> python -m packbuilder.build_link \\
        pairs --bundle <source bundle> --gold <packs/local-only> --out <packs/local-only>/L3d
    ... stage | recontrol | reconcile | finish --out <packs/local-only>/L3d            (no database)

PAIRS. The pool is every gold pair kmeval already holds: the owner's three sittings, the owner's Chinese
pairs, the labelled Chinese pairs (``build_adjudication``), and the 239 synthetic canaries. Each is written
into a test database (``link_store``, rolled back) and goes through production's link stage up to the model:
admission, the candidate generators, the hand-over of two rows with one name, the code vetoes,
``build_pack``. A pair is kept when today's stage WOULD ASK THE MODEL about it. The others are counted by the
reason:

* ``no_passage``: a side has no passage we can show (no fact, or no quote / chunk that writes one of its
  names);
* ``holder``: admission reads a side as no thing of its own; * ``not_proposed``: no generator looks at the
  pair;
* ``veto:<rule>``: code decides it; * ``not_a_row``: a canary with a class no store row can have.

WHY THE LABELS ARE MADE AGAIN. The former labels were given on names and up to four facts. With the passages
in view, a visible share of the "same" labels joins two different things of one name (as if a pump and a
planet were one because both are called Mercury). A suite that kept them would reward false merges. So the
kept pairs are read again on the link stage's own evidence: ``stage`` writes two blind passes (rubric
adj_label_v2, the canaries as known-label controls), ``reconcile`` the disagreements, and ``finish`` applies
the result (``unsure`` is dropped). The former label stays in the report as a count, never in the pack.

THE CONTROLS are drawn only from the pairs whose shown text has one answer for every careful reader
(``CLEAR``: the ids, with who marked them and when). A round whose main pairs are all answered, but whose
controls failed, may draw a new set ONCE (``recontrol``): sixteen new controls a pass, beside the old ones,
which stay on record with their answers. The bar is the same and is read on the new set alone; the report
counts both. No main pair is asked again and no main answer is shown to anyone before the bar is met.

KNOWN LIMITS, stated in the pack: relations are not in the bundle (``related_to_both`` is empty), and the
generator that compares description vectors across scripts (g_vec) finds nothing without vectors.

BATCHES. Up to eight pairs of one language, drawn in a seeded order, put in the order production's plan asks
them in. Two pairs whose passages would claim the same (chunk, name) never share a batch, so a batch can be
laid in ONE store and asked by production itself: that is how ``fidelity`` proves the requests equal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import tomllib
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from kmeval.packs import AdjudicationItem, Pack, PairRec
from kmeval.suites.adjudication import linkpack
from packbuilder import build_adjudication as BA
from packbuilder import link_store as LS

SEED = "kmeval-oi1361-link"
BATCH = 8
CANARY_PACK = "kmeval-adjudication-canaries-v1-86534d29"
#: What ``finish`` writes, and ``publish`` reads.
ITEMS, REPORT = "link-items.jsonl", "link-report.json"
#: The labels, each with the sha of the pack it was given on (``finish``); the shas as staged (in ``key/``).
LABELS, STAGED, CARRIED = "labels.jsonl", "a1-packs.json", "carried.json"
PAIRS, CANARIES = "pairs.jsonl", "canary-pairs.jsonl"
#: A pass is refused under this share of its known pairs right.
CONTROLS_RIGHT, CONTROLS_OF = 15, 16
#: The canary pairs a control may be drawn from, by item id.
CLEAR = BA.PROMPTS / "adj_controls_clear.json"
#: The first draw (``stage``) and one more (``recontrol``).
MAX_DRAWS = 2
PROMPTS = (BA.PROMPTS / "adj_label_v2.md", BA.PROMPTS / "adj_adjudicate_v2.md")
#: tokens of one pair's answer to one question (measured on the former suite: ~660 a batch of eight)
TOKENS_PER_ANSWER = 85


def _h(*parts: str) -> str:
    return hashlib.sha256("|".join([SEED, *parts]).encode()).hexdigest()


def engine() -> sa.Engine:
    url = os.environ["KM_DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    return sa.create_engine(url)


@contextmanager
def test_store(db: sa.Engine) -> Iterator[sa.Connection]:
    """A transaction on a km_test database that is ALWAYS rolled back."""
    with db.connect() as conn:
        LS.assert_test_database(conn)
        try:
            yield conn
        finally:
            conn.rollback()


@contextmanager
def stated_model(root: str = "kmeval/pack-build") -> Iterator[None]:
    """A model record of our own: the plan asks who serves before it asks anything (R-147-264)."""
    from kmeval.capture import identity

    before = os.environ.get(identity.MODEL_MAP_ENV)
    with tempfile.TemporaryDirectory() as d:
        path = identity.write_model_map(Path(d) / "map.json", root, 131072)
        os.environ[identity.MODEL_MAP_ENV] = str(path)
        try:
            yield
        finally:
            if before is None:
                os.environ.pop(identity.MODEL_MAP_ENV)
            else:
                os.environ[identity.MODEL_MAP_ENV] = before


class CannotTell:
    """Answers every question with "cannot tell": the plan then ends after one round and joins nothing."""

    def generate(self, messages: list[dict[str, str]], **_kw: Any) -> str:
        ids = [i["id"] for i in json.loads(messages[-1]["content"])]
        return json.dumps([{"id": i, "verdict": "abstain", "confidence": 0.5, "why": ""} for i in ids])


@dataclass
class Asked:
    """One kept pair: the frozen pack, and its place in the order production asks pairs in."""

    pair: PairRec
    language: str
    order: tuple[Any, ...]
    mentions: frozenset[tuple[str, str]]


def plan_store(conn: sa.Connection, seeded: Sequence[LS.Seeded], toml: Mapping[str, Any], llm: Any) -> Any:
    """Production's plan (``plan.plan_pairs``) over the seeded pairs of this store."""
    from km.graph.contract.link import CandidateBatch
    from km.graph.link.cells import switches
    from km.graph.link.decide import Calls, configure
    from km.graph.link.plan import plan_pairs
    from km.graph.link.run import built_parts

    rows = tuple(r for s in seeded for r in LS.candidates(conn, s, toml))
    return plan_pairs(
        conn,
        CandidateBatch(rows),
        on=switches(toml),
        vetoes=built_parts().vetoes,
        serve=configure(toml),
        llm=Calls(llm),
        release=lambda: None,
        width=1,
    )


def ask_one(
    conn: sa.Connection, bundle: LS.Bundle, p: PairRec, language: str, toml: Mapping[str, Any]
) -> tuple[str, Asked | None]:
    """(why the pair is left out, ``None``) or ("asked", the kept pair)."""
    from km.graph.link import plan as P

    classes = {p.row[w].get("entity_class") or "instance" for w in ("left", "right")}
    if not classes <= {"instance", "reference"}:
        return "not_a_row", None
    s = LS.seed(conn, bundle, p.row, language, toml, LS.attribute(conn))
    if not all(s.sources.values()):
        return "no_passage", None
    rows = conn.execute(sa.text("SELECT standing FROM km.entities")).scalars().all()
    if "holder" in rows:
        return "holder", None
    built: list[Any] = []
    real = P.build_pack

    def spy(*a: Any, **k: Any) -> Any:
        built.append(real(*a, **k))
        return built[-1]

    P.build_pack = spy
    try:
        plan = plan_store(conn, [s], toml, CannotTell())
    finally:
        P.build_pack = real
    if not plan.steps:
        return "not_proposed", None
    (step,) = plan.steps
    if step.veto is not None:
        return f"veto:{step.veto}", None
    (pack,) = built
    link = {
        "pack": linkpack.freeze(pack),
        "built": linkpack.built_under(toml),
        "generators": list(step.generators),
        "cell": step.cell,
        # per side of the ROW (left / right): where its passages come from (link_store)
        "passages": {w: dict(Counter(v)) for w, v in s.sources.items()},
    }
    mentions = conn.execute(sa.text("SELECT chunk_id::text, surface FROM km.entity_mentions")).all()
    kept = p.model_copy(update={"link": link})
    return "asked", Asked(
        kept, language, (step.a.order, step.b.order), frozenset((m[0], m[1]) for m in mentions)
    )


def pool(bundle: Path, gold: Path, gold_root: Path) -> list[tuple[str, PairRec]]:
    """Every gold pair kmeval holds, once each (the owner's label before a silver one), with its language
    group."""
    own, _census = BA.load_owner_gold(gold_root)
    han = BA.load_han_owner(bundle, rule="pair_script") or []
    rows = {r["pair_key"]: r for r in BA.load_han_queue(bundle)}
    silver, _stats = BA.finalize(gold / "L3c", rows, rule="pair_script")
    out: dict[str, tuple[str, PairRec]] = {}
    for p in [*han, *own, *silver]:
        # "mixed": Latin names whose facts are quoted in Russian; production takes the cell from the facts
        out.setdefault(p.pair_key, ("ru" if p.script_class == "mixed" else p.script_class, p))
    return list(out.values())


def batches(kept: Sequence[Asked], *, canary: bool) -> list[AdjudicationItem]:
    out: list[AdjudicationItem] = []
    by_lang: dict[str, list[Asked]] = defaultdict(list)
    for a in sorted(kept, key=lambda a: _h(a.pair.item_id)):
        by_lang[a.language].append(a)
    for lang in sorted(by_lang):
        bins: list[list[Asked]] = []
        for a in by_lang[lang]:
            home = next(
                (b for b in bins if len(b) < BATCH and not any(a.mentions & o.mentions for o in b)), None
            )
            if home is None:
                bins.append(home := [])
            home.append(a)
        for b in bins:
            b.sort(key=lambda a: a.order)
            iid = f"{'lc' if canary else 'ln'}-{lang}-{len(out):03d}"
            pairs = [a.pair for a in b]
            out.append(
                AdjudicationItem.model_validate(
                    {
                        "item_id": iid,
                        "language": lang,
                        "canary": canary,
                        "pairs": [p.model_dump() for p in pairs],
                    }
                )
            )
    return out


def budget_tokens(items: Sequence[AdjudicationItem], replicates: int = 2) -> int:
    """Planned answer tokens: the first question twice, and the two second looks for half the pairs."""
    n = sum(len(i.pairs) for i in items)
    return int(n * TOKENS_PER_ANSWER * replicates * 1.5)


def collect(
    bundle_dir: Path, gold: Path, gold_root: Path, toml: Mapping[str, Any]
) -> tuple[list[Asked], list[Asked], dict[str, Any]]:
    """(the main pairs, the canaries, the counts) of what today's link stage would ask."""
    main = [(lang, p, False) for lang, p in pool(bundle_dir, gold, gold_root)]
    canaries = Pack(gold / "L3c" / "packs" / CANARY_PACK)
    can = [(i.language, p, True) for i in canaries.items for p in i.pairs]
    want = {
        c["doc_sha256"] for _l, p, _c in [*main, *can] for w in ("left", "right") for c in p.row[w]["claims"]
    }
    bundle = LS.Bundle(bundle_dir, want)
    kept: dict[bool, list[Asked]] = {False: [], True: []}
    why: dict[str, Counter[str]] = defaultdict(Counter)
    db = engine()
    with stated_model():
        for lang, p, canary in [*main, *can]:
            with test_store(db) as conn:
                reason, a = ask_one(conn, bundle, p, lang, toml)
            why["canary" if canary else lang][f"{p.gold}/{reason}"] += 1
            if a is not None:
                kept[canary].append(a)
    return (
        kept[False],
        kept[True],
        {
            "built": linkpack.built_under(toml),
            "source_bundle_sha": BA.bundle_sha(bundle_dir),
            "pool": {k: dict(sorted(v.items())) for k, v in sorted(why.items())},
            "kept_under_former_labels": composition(kept[False]),
            "canaries": composition(kept[True]),
        },
    )


# ------------------------------------------------------------------------------------------------- the labels


def label_row(p: PairRec) -> dict[str, Any]:
    """What a labeller sees of a pair: the link pack's own evidence (``build_adjudication.render_side``)."""
    assert p.link is not None
    pack = json.loads(p.link["pack"])
    out: dict[str, Any] = {"pair_key": p.pair_key}
    for w in ("left", "right"):
        s = pack[w]
        out[w] = {
            **s["facts"],
            "description": s["description"],
            "claims": s["claims"],
            "passages": s["passages"],
        }
    return out


def carried(main: Sequence[Asked], labels: Path | None) -> dict[str, str]:
    """The labels of an earlier round that still hold: the same pair, showing the same."""
    if labels is None or not labels.is_file():
        return {}
    now = pack_shas(main)
    rows = [json.loads(x) for x in labels.read_text(encoding="utf-8").splitlines()]
    return {r["pair_key"]: r["label"] for r in rows if now.get(r["pair_key"]) == r["pack_sha"]}


def _synthetic(a: Asked) -> bool:
    """A canary whose two sides come from the invented texts: there the answer is known. The few canaries
    quoted from real documents carry a label given without the passages, which is the very thing the round
    corrects."""
    return all(set(v) == {"quote"} for v in (a.pair.link or {})["passages"].values())


def controls_of(canaries: Sequence[Asked], draw: int = 1) -> list[BA.Control]:
    """The pairs with a known answer that a control may be, in the seeded order of this draw. Two pairs may
    share a pair key, so the origin names the item: a unit id is made from both."""
    clear = set(json.loads(CLEAR.read_text(encoding="utf-8"))["clear"])
    salt = "control" if draw == 1 else f"control|draw{draw}"
    return [
        BA.Control(
            a.pair.pair_key,
            label_row(a.pair),
            "same" if a.pair.gold == "accept" else "different",
            f"canary:{a.pair.item_id}",
        )
        for a in sorted(canaries, key=lambda a: _h(salt, a.pair.item_id))
        if _synthetic(a) and a.pair.item_id in clear
    ]


def stage(
    main: Sequence[Asked], canaries: Sequence[Asked], out: Path, earlier: Path | None = None
) -> dict[str, Any]:
    if any((out / "out").glob("A1-*/*.labels.jsonl")) or any((out / "calls").glob("*.sqlite")):
        raise BA.BuildError(
            "this round has answers: staging it again would draw new controls and lose the record of the old"
            " ones. Use `recontrol`, or another --out for a new round"
        )
    kept = carried(main, earlier)
    (out / "key").mkdir(parents=True, exist_ok=True)
    (out / "key" / CARRIED).write_text(json.dumps(kept, indent=1) + "\n", encoding="utf-8")
    main = [a for a in main if a.pair.pair_key not in kept]
    if not main:
        (out / "key" / STAGED).write_text("{}\n", encoding="utf-8")
        return {"units": 0, "carried": len(kept)}
    controls = controls_of(canaries)
    if not controls:
        raise BA.BuildError(f"no canary pair may be a control: {CLEAR.name} names none of them")
    res = BA.stage_labels([label_row(a.pair) for a in main], controls, out, seed=SEED, prompt=PROMPTS[0])
    (out / "key" / STAGED).write_text(json.dumps(pack_shas(main), indent=1) + "\n", encoding="utf-8")
    return {**res, "carried": len(kept)}


def pack_shas(pairs: Sequence[Asked], by: str = "pair_key") -> dict[str, str]:
    """``{pair_key: sha of the frozen pack}``: which pairs these are, and what each one shows. (Two canaries
    may share a pair key: they go by ``item_id``.)"""
    return {getattr(a.pair, by): linkpack.pack_sha((a.pair.link or {})["pack"]) for a in pairs}


def last_draw(key: Mapping[str, Any]) -> int:
    """How often controls were drawn for this round (a control without a number is of the first draw)."""
    return max((c.get("draw", 1) for c in key["controls"].values()), default=1)


def read_controls(out: Path) -> tuple[dict[str, Any], str | None]:
    """(the controls of each pass, why a pass is not believed or ``None``). The LAST draw decides; an earlier
    one is counted beside it."""
    key = json.loads((out / "key" / "a1-key.json").read_text(encoding="utf-8"))
    last = last_draw(key)
    res: dict[str, Any] = {}
    problem = None
    for ps, shards in key["passes"].items():
        recs = BA.read_pass(shards)
        draws = []
        for d in range(1, last + 1):
            got = [
                (c["expected"], recs[u].label)
                for u, c in key["controls"].items()
                if c["pass"] == ps and c.get("draw", 1) == d
            ]
            right = sum(want == label for want, label in got)
            joined = sum((want, label) == ("different", "same") for want, label in got)
            draws.append({"shown": len(got), "right": right, "false_same": joined})
        res[ps] = draws[-1] if last == 1 else {**draws[-1], "draw": last, "earlier_draws": draws[:-1]}
        shown, right, joined = (draws[-1][k] for k in ("shown", "right", "false_same"))
        if not shown or right * CONTROLS_OF < CONTROLS_RIGHT * shown or joined:
            problem = problem or (
                f"pass {ps} is not good enough: {right} of {shown} known right (needed:"
                f" {CONTROLS_RIGHT} of {CONTROLS_OF}), {joined} different pairs called the same (allowed: 0)"
            )
    return res, problem


def check_controls(out: Path) -> dict[str, Any]:
    """A pass is believed when it got the pairs with a known answer right: at least 15 of 16, and never
    ``same`` for two things known to be different. Raises otherwise."""
    res, problem = read_controls(out)
    if problem:
        raise BA.BuildError(problem)
    return res


def recontrol(canaries: Sequence[Asked], out: Path) -> dict[str, Any]:
    """A second set of sixteen controls for each pass, in a shard of their own. Only for a round whose main
    pairs are all answered and whose controls failed, and only once. The old shards and label files are not
    touched, and nothing of an answer is returned: counts of the new controls only."""
    path = out / "key" / "a1-key.json"
    key = json.loads(path.read_text(encoding="utf-8"))
    draw = last_draw(key) + 1
    if draw > MAX_DRAWS:
        raise BA.BuildError(f"the controls were drawn {MAX_DRAWS} times: a third is not allowed")
    if (out / "key" / "a2-key.json").exists():
        raise BA.BuildError("the disagreements were already staged: these answers have been read")
    _res, problem = read_controls(out)  # raises when an answer is missing
    if problem is None:
        raise BA.BuildError("both passes met the bar: there is nothing to draw again")
    # a pair no reader of this round has seen comes first
    shown = {json.dumps({**c["render"], "unit_id": ""}, sort_keys=True) for c in key["controls"].values()}
    in_main = {u["pair_key"] for u in key["units"].values()}
    pool = [
        (json.dumps(BA.render_unit("", c.row), sort_keys=True) in shown, c)
        for c in controls_of(canaries, draw)
        if c.pair_key not in in_main
    ]
    pool.sort(key=lambda x: x[0])  # stable: the seeded order holds within each half
    if len(pool) < CONTROLS_OF * len(key["passes"]):
        raise BA.BuildError(f"{len(pool)} pairs may be a control: too few for {CONTROLS_OF} a pass")
    report: dict[str, Any] = {"draw": draw, "passes": {}}
    files: dict[Path, str] = {}
    for i, (ps, shards) in enumerate(key["passes"].items()):
        mine = pool[i * CONTROLS_OF : (i + 1) * CONTROLS_OF]
        kinds = Counter(c.expected for _seen, c in mine)
        if len(kinds) < 2:
            raise BA.BuildError(f"the new controls of pass {ps} are all of one kind: they would test nothing")
        sid = f"A1-{ps}-draw{draw}"
        base = out / "out" / f"A1-{ps}" / f"draw{draw}"
        lines = []
        ids = []
        for _seen, c in mine:
            uid = "u-" + _h("control", sid, c.pair_key, c.origin)[:16]
            render = BA.render_unit(uid, c.row)
            BA.assert_blind(render)
            if uid in key["controls"]:
                raise BA.BuildError("two controls share a unit id")
            key["controls"][uid] = {
                "pair_key": c.pair_key,
                "expected": c.expected,
                "origin": c.origin,
                "pass": ps,
                "draw": draw,
                "render": render,
            }
            ids.append(uid)
            lines.append(BA._line(render) + "\n")
        shard = {
            "shard": sid,
            **{
                k: str(base.with_name(f"{base.name}.{ext}"))
                for k, ext in (
                    ("render", "render.jsonl"),
                    ("prompt", "prompt.md"),
                    ("output", "labels.jsonl"),
                )
            },
            "unit_ids": ids,
            "controls": ids,
        }
        shards.append(shard)
        files[Path(shard["render"])] = "".join(lines)
        files[Path(shard["prompt"])] = BA._fill(
            PROMPTS[0].read_text(encoding="utf-8"),
            SHARD_ID=sid,
            N_UNITS=len(ids),
            RENDER_PATH=shard["render"],
            OUTPUT_PATH=shard["output"],
        )
        report["passes"][ps] = {
            "new_controls": len(ids),
            **dict(sorted(kinds.items())),
            "shown_before": sum(seen for seen, _c in mine),
        }
    for p, text in files.items():
        p.write_text(text, encoding="utf-8")
    tmp = path.with_suffix(".tmp")  # the key last, and whole: until then the round is the old one
    tmp.write_text(json.dumps(key, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return report


def labelled(main: Sequence[Asked], out: Path) -> tuple[list[Asked], dict[str, Any]]:
    """The pairs under their new labels; ``moved`` counts the former label beside the new one."""
    staged = json.loads((out / "key" / STAGED).read_text(encoding="utf-8"))
    labels: dict[str, str] = json.loads((out / "key" / CARRIED).read_text(encoding="utf-8"))
    stats: dict[str, Any] = {"carried": len(labels)}
    if staged:
        controls = check_controls(out)
        fresh, counts = BA.final_labels(out)
        if set(fresh) != set(staged):
            raise BA.BuildError("the labels are not those of the staged pairs")
        labels |= fresh
        stats |= {**counts, "controls": controls}
    now = pack_shas(main)
    if set(labels) != set(now) or any(now[k] != v for k, v in staged.items()):
        raise BA.BuildError("the labels were given on other pairs than these: stage them again")
    stats["moved"] = dict(sorted(Counter(f"{a.pair.gold}->{labels[a.pair.pair_key]}" for a in main).items()))
    kept = [
        replace(a, pair=a.pair.model_copy(update={"gold": BA.LABEL_GOLD[lab], "trust": "silver"}))
        for a in main
        if (lab := labels[a.pair.pair_key]) != "unsure"
    ]
    rows = [{"pair_key": k, "pack_sha": now[k], "label": lab} for k, lab in sorted(labels.items())]
    _write(out / LABELS, rows)
    return kept, stats


def why_not_these(src: Path, bundle_dir: Path, gold: Path, toml: Mapping[str, Any]) -> str | None:
    """Pack the pairs again, as this km does it now: ``None`` when they are the pairs that were labelled,
    each showing the same, else what differs. Needs a km_test database."""
    main, canaries, _report = collect(bundle_dir, gold, BA.GOLD_ROOT, toml)
    labels = {
        r["pair_key"]: r["pack_sha"] for r in map(json.loads, (src / LABELS).read_text("utf-8").splitlines())
    }
    known = pack_shas(load_pairs(src / CANARIES), "item_id")
    items = [
        AdjudicationItem.model_validate_json(x)
        for x in (src / ITEMS).read_text(encoding="utf-8").splitlines()
    ]
    for what, now, then in (
        ("pairs", pack_shas(main), labels),
        ("canaries", pack_shas(canaries, "item_id"), known),
    ):
        if now != then:
            other = sum(now[k] != then[k] for k in now.keys() & then.keys())
            return (
                f"the {what} are not those that were labelled: {len(now.keys() - then.keys())} new,"
                f" {len(then.keys() - now.keys())} gone, {other} show something else. Run"
                " build_link again; `stage --carry` keeps the labels of the pairs that show the same"
            )
    for i in items:
        for p in i.pairs:
            shown = linkpack.pack_sha((p.link or {}).get("pack", ""))
            if (known.get(p.item_id) if i.canary else labels.get(p.pair_key)) != shown:
                return f"{p.item_id}: the pack item is not the pair that was labelled"
    return None


# --------------------------------------------------------------------------------------------------- on disk


def _write(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows]
    path.write_text("".join(x + "\n" for x in lines), encoding="utf-8")


def _as_row(a: Asked) -> dict[str, Any]:
    # the former manifest row is not carried: the link pack is the whole input of the suite
    pair = a.pair.model_copy(update={"row": {}}).model_dump(mode="json")
    return {"language": a.language, "order": a.order, "mentions": sorted(a.mentions), "pair": pair}


def load_pairs(path: Path) -> list[Asked]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        mentions = frozenset((c, s) for c, s in r["mentions"])
        out.append(
            Asked(PairRec.model_validate(r["pair"]), r["language"], tuple(map(tuple, r["order"])), mentions)
        )
    return out


def composition(kept: Sequence[Asked]) -> dict[str, Any]:
    ps = [(a.language, a.pair) for a in kept]
    link = [p.link or {} for _l, p in ps]
    return {
        "n": len(ps),
        "language_gold": dict(sorted(Counter(f"{lang}/{p.gold}" for lang, p in ps).items())),
        "trust": dict(sorted(Counter(p.trust for _l, p in ps).items())),
        "signal": sum(p.signal for _l, p in ps),
        "cells": dict(sorted(Counter(x["cell"] for x in link).items())),
        "generators": dict(sorted(Counter(g for x in link for g in x["generators"]).items())),
        # the weaker side of each pair: "chunk" = a full passage of the document, "quote" = the quoted
        # sentence only
        "passages": dict(
            sorted(
                Counter(
                    "chunk" if all("chunk" in v for v in x["passages"].values()) else "quote" for x in link
                ).items()
            )
        ),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.build_link")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for cmd in ("pairs", "stage", "recontrol", "reconcile", "finish"):
        sp = sub.add_parser(cmd)
        sp.add_argument("--out", type=Path, required=True, help="a directory under local-only/")
        if cmd == "stage":
            sp.add_argument("--carry", type=Path, help="labels.jsonl of an earlier round (another --out)")
        if cmd == "pairs":
            sp.add_argument("--bundle", type=Path, required=True)
            sp.add_argument("--gold", type=Path, required=True, help="packs/local-only of the main checkout")
            sp.add_argument("--gold-root", type=Path, default=BA.GOLD_ROOT)
            sp.add_argument("--km-toml", type=Path, default=BA.REPO / "km.toml")
    a = ap.parse_args(argv)
    out = BA.require_local_only(a.out)
    main_path, canary_path = out / PAIRS, out / CANARIES
    if a.cmd == "pairs":
        toml = tomllib.loads(a.km_toml.read_text(encoding="utf-8"))
        main_pairs, canaries, report = collect(a.bundle, a.gold, a.gold_root, toml)
        out.mkdir(parents=True, exist_ok=True)
        _write(main_path, [_as_row(x) for x in main_pairs])
        _write(canary_path, [_as_row(x) for x in canaries])
        (out / "pairs-report.json").write_text(
            json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    elif a.cmd == "stage":
        report = stage(load_pairs(main_path), load_pairs(canary_path), out, a.carry)
    elif a.cmd == "recontrol":
        report = recontrol(load_pairs(canary_path), out)
    elif a.cmd == "reconcile":
        check_controls(out)  # before anyone reads the disagreements
        report = BA.stage_reconcile(out, seed=SEED, prompt=PROMPTS[1])
    else:
        kept, stats = labelled(load_pairs(main_path), out)
        canaries = load_pairs(canary_path)
        items = [*batches(kept, canary=False), *batches(canaries, canary=True)]
        _write(out / ITEMS, [i.model_dump(mode="json") for i in items])
        report = {
            **json.loads((out / "pairs-report.json").read_text(encoding="utf-8")),
            "labels": stats,
            "kept": composition(kept),
            "items": len(items),
            "budget_output_tokens": budget_tokens(items),
        }
        (out / REPORT).write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
