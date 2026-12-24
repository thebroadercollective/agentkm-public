"""THE AUTHORING WINDOW's steps (card 2.8), each a function of the run root, so the operator lane runs them in order:

  author-stage canary  W-1: the first seed of each cell, one shard a class (8 seeds)
  author-stage main    W-2: every other drawn seed, shards by measured bytes
  author-accept        acceptance by code, outcomes by class and language (the canary's STOP rules read it)
  second-stage         W-3: the sweep, then SECOND on the first k + 1 accepted seeds of each cell (one reserve)
  second-accept
  reconcile-stage      W-4: RECONCILE on the same items
  reconcile-accept     the gold; the floors again (a question under them is a recorded outcome)
  freeze               T = the first k fully accepted questions of each cell in draw order; the pack, the capture
                       list and the three canary ids (local-only); PACK-COUNTS.out (counts)
Every step reads only what the earlier steps wrote; a shard is read only after its clean transcript audit. The outcome
ledger (seed key -> its recorded outcome) is what Q3 reads: no seed is skipped without its record."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import accept as A
from . import const as C
from . import pack as P
from . import stage as S
from . import sweep as W
from .util import Refused, dump_jsonl, excl_write, local_only, read_jsonl, sha_file

STATE = "window-state.json"


# ------------------------------------------------------------------------------------------------ the frozen draw
def draw_paths(run: Path) -> tuple[Path, Path]:
    run = Path(run).absolute()
    return run / "local-only" / "draw" / "seeds-T.jsonl", run / "pack" / "draw-manifest.json"


def load_draw(run: Path) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    seeds_p, man_p = draw_paths(run)
    man = json.loads(man_p.read_text(encoding="utf-8"))
    if sha_file(seeds_p) != man["passages_sha256"]:
        raise Refused("the seeds file is not the draw manifest's")
    seeds = read_jsonl(seeds_p)
    if [s["seed_key"] for s in seeds] != [s["seed_key"] for s in man["seeds"]]:
        raise Refused("the seeds file's order is not the manifest's")
    return seeds, man, sha_file(man_p)


def languages_of(man: Mapping[str, Any]) -> dict[str, str | None]:
    """D-1966: the K0 document languages FROZEN at the draw (raw sha256 -> language code), checked against their
    sha256 in the manifest: the ONE source of Q8's languages at acceptance and at item-audit (never a live store)."""
    from .draw import languages_sha

    got = man.get("doc_languages")
    if not isinstance(got, dict) or not got:
        raise Refused(
            "the draw manifest carries no frozen document languages (D-1966): re-draw with this kit"
        )
    langs = {str(k): (None if v is None else str(v)) for k, v in got.items()}
    if languages_sha(langs) != man.get("doc_languages_sha256"):
        raise Refused(
            "the frozen document languages are not the draw manifest's (their sha256 differs)"
        )
    return langs


def frozen_languages(run: Path) -> dict[str, str | None]:
    _seeds, man, _sha = load_draw(run)
    return languages_of(man)


def item_audit_inputs(
    run: Path,
    *,
    store_name: str,
    identity_sha: str | None,
    identity_ok: bool,
    store_docs: Mapping[str, Any],
    raw_kept: frozenset[str],
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    canon_files: int,
    excluded_docs: frozenset[str],
    excluded_keys: frozenset[str],
    redraw_keys_sha: str | None,
    bprime: frozenset[str],
    kit_sha: str,
    synthetic: frozenset[str],
    inputs_now: Mapping[str, str] | None = None,
) -> Any:
    """The T-FIT audit's inputs on the frozen pack. ``store_docs`` is the audited store's document read: its KEYS are
    Q5's presence; its language labels are NEVER read (D-1966): Q8 reads the languages frozen at the draw."""
    from . import audit as AU

    run = Path(run).absolute()
    _seeds, man, man_sha = load_draw(run)
    st = load_state(run)
    lo = run / "local-only" / "pack"
    pack = read_jsonl(lo / "T-pack.jsonl")
    return AU.Inputs(
        pack=pack,
        quotas=man["quotas"],
        manifest=man,
        manifest_sha=man_sha,
        redraw_keys_sha=redraw_keys_sha,
        outcomes=st["outcomes"],
        excluded_docs=excluded_docs,
        excluded_keys=excluded_keys,
        store=AU.Store(
            store_name, identity_sha, frozenset(str(k) for k in store_docs), identity_ok
        ),
        raw_kept=raw_kept,
        canon_of=canon_of,
        family_of=family_of,
        canon_files=canon_files,
        sweep={r["item_id"]: r["sweep"] for r in pack},
        dispositions={r["item_id"]: r["dispositions"] for r in pack},
        seat_clean={
            r["item_id"]: {k: S.audit_clean(run, sid) for k, sid in r["records"].items()}
            for r in pack
        },
        list_text=(lo / "capture-list.jsonl").read_text(encoding="utf-8"),
        bprime=bprime,
        kit_sha=kit_sha,
        doc_language=languages_of(man),
        synthetic=synthetic,
        inputs_now=inputs_now,
    )


# ------------------------------------------------------------------------------------------------ state (local-only)
def _state_path(run: Path) -> Path:
    return local_only(Path(run).absolute() / "local-only" / "window" / STATE)


def load_state(run: Path) -> dict[str, Any]:
    p = _state_path(run)
    if not p.is_file():
        return {
            "author": {},
            "second": {},
            "reconcile": {},
            "outcomes": {},
            "staged": {"author": [], "second": [], "reconcile": []},
        }
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(run: Path, st: Mapping[str, Any]) -> None:
    p = _state_path(run)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


# ------------------------------------------------------------------------------------------------ AUTHOR
def author_stage(
    run: Path, which: str, seed_keys: Sequence[str] = (), *, agents_dir: Path
) -> dict[str, Any]:
    seeds, man, man_sha = load_draw(run)
    st = load_state(run)
    done = set(st["staged"]["author"])
    by_key = {s["seed_key"]: s for s in seeds}
    if which == "canary":
        if done:
            raise Refused("the author canary is the first author wave")
        firsts = []
        for cls in C.CLASSES:
            for cell in C.CELLS:
                cs = sorted(
                    (s for s in seeds if s["class"] == cls and s["cell"] == cell),
                    key=lambda s: s["position"],
                )
                firsts += cs[: C.CANARY_PER_CELL]
        groups = [[S.author_unit(s) for s in firsts if s["class"] == cls] for cls in C.CLASSES]
        todo = firsts
    elif which == "main":
        todo = [s for s in seeds if s["seed_key"] not in done]
        groups = S.pack_units([S.author_unit(s) for s in todo], "seed_id", S.fixed_bytes("author"))
    elif which == "named":
        todo = [by_key[k] for k in seed_keys if k in by_key and k not in done]
        if len(todo) != len(seed_keys):
            raise Refused("a named seed is unknown or already staged")
        groups = S.pack_units([S.author_unit(s) for s in todo], "seed_id", S.fixed_bytes("author"))
    else:
        raise Refused(f"unknown author wave {which!r}")
    ctx = {S.seed_id(s["seed_key"]): {"seed_key": s["seed_key"]} for s in todo}
    rec = S.stage(
        run,
        "author",
        groups,
        "seed_id",
        ctx,
        agents_dir=agents_dir,
        extra={"which": which, "draw_manifest_sha256": man_sha},
    )
    st["staged"]["author"] += [s["seed_key"] for s in todo]
    save_state(run, st)
    return rec


def author_accept(
    run: Path,
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    *,
    audited: bool = True,
) -> dict[str, Any]:
    seeds, man, _sha = load_draw(run)
    doc_language = languages_of(man)  # D-1966: Q8's one source, frozen at the draw
    by_key = {s["seed_key"]: s for s in seeds}
    st = load_state(run)
    stats: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    by_lang: dict[str, Counter[str]] = {}
    pending = 0
    for rec in S.stage_records(run, "author"):
        reg = S.registry(run, rec["wave"])
        got, pend = S.shard_outputs(run, rec["wave"], "seed_id", audited=audited)
        pending += len(pend)
        for sid, (shard, out) in got.items():
            key = reg["units"][sid]["seed_key"]
            if key in st["author"] or key in st["outcomes"]:
                continue
            seed = by_key[key]
            r, why = A.accept_author(
                out,
                seed,
                canon_of,
                family_of,
                item=S.item_id(key),
                stats=stats,
                doc_language=doc_language,
            )
            outcomes[why.split(":", 1)[0] if why.startswith("malformed") else why] += 1
            by_lang.setdefault(seed["cell"], Counter())[why] += 1
            if r is None:
                st["outcomes"][key] = f"author:{why}"
            else:
                st["author"][key] = {**r, "author_shard": shard}
    save_state(run, st)
    return {
        "outcomes": dict(sorted(outcomes.items())),
        "stats": dict(sorted(stats.items())),
        "pending": pending,
        "by_cell": {k: dict(sorted(v.items())) for k, v in sorted(by_lang.items())},
    }


# ------------------------------------------------------------------------------------------------ SWEEP + SECOND
def _accepted_in_order(
    seeds: Sequence[Mapping[str, Any]], got: Mapping[str, Any], cls: str, cell: str
) -> list[str]:
    return [
        s["seed_key"]
        for s in sorted(
            (s for s in seeds if s["class"] == cls and s["cell"] == cell),
            key=lambda s: s["position"],
        )
        if s["seed_key"] in got
    ]


def second_candidates(run: Path, extra: int = C.SECOND_RESERVE) -> list[str]:
    """In each cell the first k + extra AUTHOR-accepted seeds (draw order) not yet dropped later."""
    seeds, man, _sha = load_draw(run)
    st = load_state(run)
    live = {k: v for k, v in st["author"].items() if k not in st["outcomes"]}
    out: list[str] = []
    for cls in C.CLASSES:
        for cell in C.CELLS:
            k = int(man["quotas"][cell])
            out += _accepted_in_order(seeds, live, cls, cell)[: k + extra]
    return out


def second_stage(
    run: Path,
    tree: W.CanonTree,
    frame_docs: Sequence[str],
    *,
    agents_dir: Path,
    canary: bool = False,
) -> dict[str, Any]:
    """W-3: the sweep, then SECOND. With ``canary`` only the first shard's units are staged, as their own wave (read
    as a canary before the rest go, card 2.8); the next call stages the rest."""
    seeds, man, _sha = load_draw(run)
    # D-1966: the window labels' languages, from the same frozen source
    language_of = languages_of(man)
    by_key = {s["seed_key"]: s for s in seeds}
    st = load_state(run)
    todo = [k for k in second_candidates(run) if k not in st["staged"]["second"]]
    if not todo:
        raise Refused("no AUTHOR-accepted candidate is left to stage for SECOND")
    units, ctx = [], {}
    for key in todo:
        rec = st["author"][key]
        seed = by_key[key]
        spans = [
            (str(p["doc_sha256"]), int(p["char_start"]), int(p["char_start"]) + len(str(p["text"])))
            for p in seed["passages"]
        ]
        pool, ledger = W.pool_for(
            tree, rec["item_id"], rec["terms"], frame_docs, spans, language_of
        )
        units.append(S.second_unit(rec, seed, pool))
        ctx[rec["item_id"]] = {"seed_key": key, "pool": pool, "ledger": ledger}
    groups = S.pack_units(units, "item_id", S.fixed_bytes("second"))
    if canary:
        groups = groups[:1]
        first = {str(u["item_id"]) for u in groups[0]}
        todo = [k for k in todo if st["author"][k]["item_id"] in first]
        ctx = {k: v for k, v in ctx.items() if k in first}
    rec = S.stage(
        run, "second", groups, "item_id", ctx, agents_dir=agents_dir, extra={"canary": canary}
    )
    st["staged"]["second"] += todo
    save_state(run, st)
    return rec


def second_accept(
    run: Path, canon_of: Callable[[str], str | None], *, audited: bool = True
) -> dict[str, Any]:
    seeds, _man, _sha = load_draw(run)
    by_key = {s["seed_key"]: s for s in seeds}
    st = load_state(run)
    stats: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    pending = 0
    for rec in S.stage_records(run, "second"):
        reg = S.registry(run, rec["wave"])
        got, pend = S.shard_outputs(run, rec["wave"], "item_id", audited=audited)
        pending += len(pend)
        for iid, (shard, out) in got.items():
            c = reg["units"][iid]
            key = c["seed_key"]
            if key in st["second"]:
                continue
            facts, disp, why = A.accept_second(out, by_key[key], c["pool"], canon_of, stats=stats)
            outcomes[why] += 1
            if facts is None:
                raise Refused(f"shard {shard}: a structural problem ({why}): re-dispatch the shard")
            st["second"][key] = {
                "facts": facts,
                "dispositions": disp,
                "ledger": c["ledger"],
                "second_shard": shard,
            }
    save_state(run, st)
    return {
        "outcomes": dict(sorted(outcomes.items())),
        "stats": dict(sorted(stats.items())),
        "pending": pending,
    }


# ------------------------------------------------------------------------------------------------ RECONCILE
def reconcile_stage(
    run: Path, canon_of: Callable[[str], str | None], *, agents_dir: Path
) -> dict[str, Any]:
    st = load_state(run)
    todo = [
        k
        for k in st["staged"]["second"]
        if k in st["second"] and k not in st["staged"]["reconcile"]
    ]
    if not todo:
        raise Refused("no SECOND-accepted item is left to stage for RECONCILE")
    units, ctx = [], {}
    for key in todo:
        a = st["author"][key]
        facts = [*a["facts"], *st["second"][key]["facts"]]
        units.append(S.reconcile_unit(a["item_id"], a["question"], facts, canon_of))
        ctx[a["item_id"]] = {"seed_key": key}
    groups = S.pack_units(units, "item_id", S.fixed_bytes("reconcile"))
    rec = S.stage(run, "reconcile", groups, "item_id", ctx, agents_dir=agents_dir)
    st["staged"]["reconcile"] += todo
    save_state(run, st)
    return rec


def reconcile_accept(
    run: Path,
    family_of: Callable[[str], str],
    *,
    audited: bool = True,
) -> dict[str, Any]:
    doc_language = frozen_languages(run)  # D-1966: Q8's one source, frozen at the draw
    st = load_state(run)
    stats: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    pending = 0
    for rec in S.stage_records(run, "reconcile"):
        reg = S.registry(run, rec["wave"])
        got, pend = S.shard_outputs(run, rec["wave"], "item_id", audited=audited)
        pending += len(pend)
        for iid, (shard, out) in got.items():
            key = reg["units"][iid]["seed_key"]
            if key in st["reconcile"] or key in st["outcomes"]:
                continue
            a = st["author"][key]
            facts = [*a["facts"], *st["second"][key]["facts"]]
            gold, why = A.accept_reconcile(out, facts, stats=stats)
            if gold is None and why.startswith("malformed"):
                raise Refused(f"shard {shard}: a structural problem ({why}): re-dispatch the shard")
            if gold is not None:
                A.demote_core(gold, doc_language, stats)
                fl = A.floors(a["class"], gold, family_of)
                if fl is not None:
                    gold, why = None, f"under_floor_after_reconcile:{fl}"
            outcomes[why] += 1
            if gold is None:
                st["outcomes"][key] = f"reconcile:{why}"
            else:
                st["reconcile"][key] = {"gold": gold, "reconcile_shard": shard}
    save_state(run, st)
    return {
        "outcomes": dict(sorted(outcomes.items())),
        "stats": dict(sorted(stats.items())),
        "pending": pending,
    }


# ------------------------------------------------------------------------------------------------ FREEZE
def pack_row(key: str, st: Mapping[str, Any], doc_ids: Mapping[str, str]) -> dict[str, Any]:
    a = st["author"][key]
    s2 = st["second"][key]
    gold = []
    for f in st["reconcile"][key]["gold"]:
        gold.append(
            {
                **{
                    k: f[k]
                    for k in ("fact_id", "statement", "core", "disagreement", "refs", "authors")
                },
                "evidence": [
                    {**e, "k0_doc_id": doc_ids.get(e["raw_sha256"])} for e in f["evidence"]
                ],
            }
        )
    return {
        "item_id": a["item_id"],
        "seed_key": key,
        "class": a["class"],
        "cell": a["cell"],
        "language_pair": a["language_pair"],
        "shape": a["shape"],
        "question": a["question"],
        "subject": a["subject"],
        "terms": a["terms"],
        "checklist": gold,
        "records": {
            "author": a["author_shard"],
            "second": s2["second_shard"],
            "reconcile": st["reconcile"][key]["reconcile_shard"],
        },
        "sweep": s2["ledger"],
        "dispositions": s2["dispositions"],
    }


def freeze(run: Path, doc_ids: Mapping[str, str]) -> dict[str, Any]:
    seeds, man, man_sha = load_draw(run)
    st = load_state(run)
    acc: dict[str, list[dict[str, Any]]] = {}
    for cls in C.CLASSES:
        for cell in C.CELLS:
            keys = _accepted_in_order(seeds, st["reconcile"], cls, cell)
            acc[f"{cls}:{cell}"] = [pack_row(k, st, doc_ids) for k in keys]
    t, short = P.select_t(acc, man["quotas"])
    if short:
        raise Refused("cells still short of their quota: " + json.dumps(short, sort_keys=True))
    lo = Path(run).absolute() / "local-only" / "pack"
    pack_p = local_only(lo / "T-pack.jsonl")
    list_p = local_only(lo / "capture-list.jsonl")
    excl_write(pack_p, P.pack_text(t))
    excl_write(list_p, P.list_text(t))
    can = P.canaries(P.list_rows(t))
    excl_write(
        local_only(lo / "canary-items.txt"), P.canary_items_text(can)
    )  # m-2: lane A's --items
    excl_write(local_only(lo / "pack-stale-keys.jsonl"), P.stale_keys(t))
    return {
        "pack": str(pack_p),
        "list": str(list_p),
        "pack_sha256": P.pack_sha(t),
        "list_sha256": sha_file(list_p),
        "draw_manifest_sha256": man_sha,
        "questions": len(t),
    }


def outcome_lines(st: Mapping[str, Any]) -> list[str]:
    """Counts of every recorded outcome class (EVAL.33's classes; no id)."""
    c = Counter(v.split(":", 2)[0] + ":" + v.split(":", 2)[1] for v in st["outcomes"].values())
    return [
        f"WINDOW outcomes recorded {sum(c.values())} | by class {json.dumps(dict(sorted(c.items())), sort_keys=True)} | "
        f"author-accepted {len(st['author'])} | second-accepted {len(st['second'])} | reconciled {len(st['reconcile'])}"
    ]


def dump_seeds(path: Path, seeds: Sequence[Mapping[str, Any]]) -> str:
    p = local_only(path)
    excl_write(p, dump_jsonl(seeds))
    return sha_file(p)


def item_rules(
    rows: Sequence[Mapping[str, Any]],
    raw_kept: frozenset[str],
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    doc_language: Mapping[str, str | None],
) -> dict[str, str]:
    """The item-level rules Q2 and Q4-Q8 of the T-FIT audit (audit.item_rules, the same code) on accepted AUTHOR
    records before the pack exists: {rule: ok | FAIL | NO READING}."""
    from . import audit as AU

    pack = [
        {
            "item_id": r["item_id"],
            "class": r["class"],
            "cell": r["cell"],
            "language_pair": r["language_pair"],
            "question": r["question"],
            "seed_key": r["seed_key"],
            "checklist": [
                {**f, "fact_id": f["ref"], "refs": [f["ref"]], "authors": ["A"]} for f in r["facts"]
            ],
        }
        for r in rows
    ]
    return AU.item_rules(pack, raw_kept, canon_of, family_of, doc_language)


def canary_check(
    run: Path,
    raw_kept: frozenset[str],
    canon_of: Callable[[str], str | None] | None = None,
    family_of: Callable[[str], str] | None = None,
) -> tuple[list[str], bool]:
    """W-1's STOP rules by code (card 2.8; review D): every canary shard's transcript audit clean; each class accepted
    on at least 2 of its 4 seeds; of the canary's QUESTION records (refusals aside), at least half pass Q7 and Q8 as
    written (else the floors or the addendum are repaired by a card revision before W-2); every accepted record's
    gold documents in the kept raw manifest. The operator's one content read (a question about boilerplate) and the
    meter's AUTHORING STOP are read beside it."""
    recs = [r for r in S.stage_records(run, "author") if r.get("which") == "canary"]
    if len(recs) != 1:
        raise Refused("no single author canary wave is staged")
    rec = recs[0]
    reg = S.registry(run, rec["wave"])
    st = load_state(run)
    seeds, _man, _sha = load_draw(run)
    cls_of = {s["seed_key"]: s["class"] for s in seeds}
    keys = [reg["units"][u]["seed_key"] for sid in reg["shards"] for u in reg["shards"][sid]]
    clean = sum(1 for s in rec["shards"] if S.audit_clean(run, s["shard_id"]))
    acc = {c: sum(1 for k in keys if cls_of[k] == c and k in st["author"]) for c in C.CLASSES}
    per_cls = {c: sum(1 for k in keys if cls_of[k] == c) for c in C.CLASSES}
    # the records acceptance passed up to the floors: accepted, or refused only by a floor (Q7 / Q8)
    questions = [
        k
        for k in keys
        if k in st["author"] or str(st["outcomes"].get(k, "")).startswith("author:under_floor")
    ]
    floors_ok = sum(1 for k in questions if k in st["author"])
    under = len(questions) - floors_ok
    off_manifest = sum(
        1
        for k in keys
        if k in st["author"]
        for f in st["author"][k]["facts"]
        for e in f["evidence"]
        if e["raw_sha256"] not in raw_kept
    )
    stops = []
    if clean != len(rec["shards"]):
        stops.append("a canary transcript audit is not clean")
    for c in C.CLASSES:
        if acc[c] < 2:
            stops.append(f"class {c} accepted on {acc[c]} of {per_cls[c]} seeds")
    if questions and floors_ok * 2 < len(questions):
        stops.append(f"{floors_ok} of {len(questions)} canary questions pass Q7 and Q8")
    if off_manifest:
        stops.append("a gold document outside the kept raw manifest")
    rules: dict[str, str] = {}
    if canon_of is not None and family_of is not None:
        acc_rows = [st["author"][k] for k in keys if k in st["author"]]
        if acc_rows:
            rules = item_rules(acc_rows, raw_kept, canon_of, family_of, frozen_languages(run))
            bad = [q for q, v in rules.items() if v != "ok"]
            if bad:
                stops.append(
                    "the item-level rules refuse the canary's accepted records: " + ",".join(bad)
                )
    else:
        stops.append("the item-level rules Q2, Q4-Q8 were not run (cannot run)")
    lines = [
        f"W-1 CANARY shards {len(rec['shards'])} clean audits {clean} | accepted "
        + " ".join(f"{c} {acc[c]} of {per_cls[c]}" for c in C.CLASSES)
        + f" | question records {len(questions)}: pass Q7 and Q8 {floors_ok}, under a floor {under} | gold entries "
        f"outside the kept raw manifest {off_manifest}",
        "W-1 CANARY item-level rules on the accepted records (Q2, Q4-Q8): "
        + (" | ".join(f"{q} {v}" for q, v in rules.items()) or "none read"),
        "W-1 CANARY owed beside this line: the operator's one content read (a question about the documents' "
        "boilerplate stops the wave) and the meter's AUTHORING STOP",
        "W-1 CANARY verdict " + ("STOP: " + "; ".join(stops) if stops else "GO to W-2"),
    ]
    return lines, bool(stops)
