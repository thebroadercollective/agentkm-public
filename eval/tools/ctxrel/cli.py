"""The run-root workflow of the OI-804 calibration (constructs (1) and (2)).

    python -m ctxrel.cli plan       --kept <local-only/kept.jsonl> [--silver-chunks <local-only/…jsonl>] --run-root R
    python -m ctxrel.cli judge      --run-root R --namespace canary --canary-queries 5 --model <alias> ...
    python -m ctxrel.cli canary     --run-root R --judge-id <engine-reported id> --out <dir>
    python -m ctxrel.cli judge      --run-root R --namespace r0 --model <alias> --thinking on|off --width W
                                    --max-tokens N [--shard i/n] [--answers]
    python -m ctxrel.cli calibrate  --run-root R --judge-id <engine-reported id> --out <dir>
    python -m ctxrel.cli distractor --run-root R --judge-id <engine-reported id> --out <dir>
    python -m ctxrel.cli judge      --run-root B --namespace bank --real-only --model <alias> ...   (owner bank)
    python -m ctxrel.cli flags      --run-root B --judge-id <engine-reported id> --namespace bank --out <dir>

``plan`` builds the planted arm and the silver ladder from the captured kept lists (synthesized outputs; no model
call) and writes counts. ``judge`` is the ONLY step that reaches a model, and only under an owner GO: it refuses to
start without ``--model`` and ``--thinking`` (there is no default judge and no default thinking state), judges one
cache namespace per invocation (``r0``, then the replicate ``r1``), resumes from the store, and may be split into
shards. It PAUSES (exit code 3) when the judge is failing — the rows stay and a re-run resumes. With
``--canary-queries N`` it judges only a seeded N-query canary under a namespace of its own, and ``canary`` then prints
a computed PROCEED / STOP (exit code 2 on STOP): the full run starts only on PROCEED. ``calibrate`` / ``distractor``
read the store and write the card's evidence files; each runs its calibration twice over the frozen store and
records that the two reports are byte-identical. Every step after ``plan`` refuses a kept or arm file whose sha256
differs from the one ``plan`` recorded.

Run root layout: ``local-only/`` holds everything with corpus text (kept lists, planted lists, ladder, answers);
``plan.json``, ``plants.jsonl`` (ids only) and ``judgements.jsonl`` (keys, view hashes and grades) carry none.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ctxrel import arms as A
from ctxrel import calibrate as C
from ctxrel import canary as CN
from ctxrel import distractor as D
from ctxrel import run as R
from ctxrel import score as S
from ctxrel import templates as T
from ctxrel.judge import GatewayJudge, Judge, serving_identity
from ctxrel.pack import (
    SILVER_PACK,
    KeptList,
    anchors,
    doc_key,
    dump_kept,
    load_kept,
    load_silver,
    require_local_only,
)
from ctxrel.store import JudgementStore
from ctxrel.view import ChunkView, chunk_view, has_line_structure, normalise

JudgeFactory = Callable[[argparse.Namespace], Judge]

#: the canary's computed verdict is STOP
EXIT_CANARY_STOP = 2
#: the judge run paused itself (too many failed judgements): fix the cause, re-run to resume
EXIT_JUDGE_PAUSED = 3
#: above this share of anchored queries with no kept chunk in an anchor document, ``plan`` refuses: the kept
#: chunks' ``doc`` is then not in the silver pack's string space (ctxrel.pack, THE ``doc`` CONTRACT)
MAX_ANCHOR_MISS_SHARE = 0.5


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _paths(root: Path) -> dict[str, Path]:
    lo = root / "local-only"
    return {
        "kept": lo / "kept.jsonl",
        "planted": lo / "planted.jsonl",
        "ladder": lo / "ladder.jsonl",
        "silver_chunks": lo / "silver-chunks.jsonl",
        "answers": lo / "answers.jsonl",
        "plants": root / "plants.jsonl",
        "plan": root / "plan.json",
        "store": root / "judgements.jsonl",
    }


def _views(
    lists: Sequence[KeptList], bad: Sequence[KeptList], ladder: Sequence[A.SilverItem]
) -> list[ChunkView]:
    out: dict[str, ChunkView] = {}
    for lst in (*lists, *bad):
        for v in S.list_views(lst):
            if v is not None:
                out[v.view_id] = v
    for it in ladder:
        try:
            v = chunk_view(it.query, it.text)
        except ValueError:
            continue
        out[v.view_id] = v
    return [out[k] for k in sorted(out)]


def _answer_views(answers: Sequence[D.Answer]) -> list[ChunkView]:
    out: dict[str, ChunkView] = {}
    for a in answers:
        for b in a.blocks:
            try:
                v = chunk_view(a.query, b.text)
            except ValueError:
                continue
            out[v.view_id] = v
    return [out[k] for k in sorted(out)]


def _load_run(root: Path) -> dict[str, Any]:
    """The run's inputs, REFUSED when a file changed after ``plan`` (the plan's counts, shards and arms describe the
    bytes it read; judging or calibrating other bytes under that plan would be a different, unrecorded run)."""
    p = _paths(root)
    plan = json.loads(p["plan"].read_text(encoding="utf-8"))
    want = {"kept": plan["inputs"]["kept_sha256"], **plan.get("arms_sha256", {})}
    for name, sha in sorted(want.items()):
        if sha is None or not p[name].exists():
            continue
        now = _sha(p[name])
        if now != sha:
            raise SystemExit(
                f"{p[name].name} changed after plan (sha256 {now[:12]}… != the plan's {sha[:12]}…): "
                "re-run `ctxrel.cli plan` on the file you mean to judge"
            )
    return {
        "plan": plan,
        "lists": load_kept(p["kept"]),
        "bad": load_kept(p["planted"]),
        "plants": A.load_plants(p["plants"]),
        "ladder": A.load_ladder(p["ladder"]) if p["ladder"].exists() else [],
    }


def cmd_plan(a: argparse.Namespace) -> int:
    root: Path = a.run_root
    p = _paths(root)
    require_local_only(a.kept)
    lists = load_kept(a.kept)
    pack = load_silver(a.pack) if a.pack.exists() else []
    if a.anchors is not None:
        raw = json.loads(a.anchors.read_text(encoding="utf-8"))
        anch = {str(k): frozenset(str(d) for d in v) for k, v in raw.items()}
    else:
        anch = anchors(pack)
    # the `doc` contract, audited BEFORE any arm is built: an anchored query normally keeps at least one chunk of
    # an anchor document; when most do not, the kept chunks' `doc` is not the silver pack's key
    anchored = [x for x in lists if x.chunks and anch.get(x.qid)]
    miss = sum(
        1
        for x in anchored
        if not ({doc_key(d) for d in anch[x.qid]} & {doc_key(c.doc) for c in x.chunks})
    )
    anchor_audit = {
        "anchored_queries": len(anchored),
        "no_kept_chunk_in_an_anchor_document": miss,
        "share": miss / len(anchored) if anchored else 0.0,
        "bar": a.max_anchor_miss_share,
    }
    if anchored and anchor_audit["share"] > a.max_anchor_miss_share:
        raise SystemExit(
            f"plan refused: {miss} of {len(anchored)} anchored queries keep no chunk of an anchor document "
            f"(share {anchor_audit['share']:.2f} > {a.max_anchor_miss_share}). The kept chunks' `doc` must be the "
            "corpus-manifest path, as in the silver judgments (ctxrel.pack: THE `doc` CONTRACT); with another key "
            "the anchor exclusion of the planted arm never matches."
        )
    bad, plants = A.build_known_bad(lists, anch, seed=a.seed, share=a.share)
    ladder: list[A.SilverItem] = []
    silver_chunks: list[A.SilverChunk] = []
    if a.silver_chunks is not None:
        require_local_only(a.silver_chunks)
        silver_chunks = A.load_silver_chunks(a.silver_chunks)
        ladder = A.build_silver_arm(silver_chunks, lists, anch, seed=a.seed)
    p["kept"].parent.mkdir(parents=True, exist_ok=True)
    if a.kept.resolve() != p["kept"].resolve():
        shutil.copyfile(a.kept, p["kept"])
    if a.silver_chunks is not None and a.silver_chunks.resolve() != p["silver_chunks"].resolve():
        shutil.copyfile(a.silver_chunks, p["silver_chunks"])

    dump_kept(p["planted"], bad)
    A.dump_ladder(p["ladder"], ladder)
    A.dump_plants(p["plants"], plants)
    templates = T.load_templates()
    views = _views(lists, bad, ladder)
    reqs = R.build_requests(views, templates)
    by_shard = [0] * a.shards
    for r in reqs:
        by_shard[R.shard_index(r, a.shards)] += 1
    plan = {
        "instrument": "ctxrel-plan-v1",
        "seed": a.seed,
        "share": a.share,
        "templates": {t.template_id: t.sha for t in templates},
        "inputs": {
            "kept_sha256": _sha(a.kept),
            "silver_chunks_sha256": _sha(a.silver_chunks) if a.silver_chunks is not None else None,
        },
        "arms_sha256": {
            "planted": _sha(p["planted"]),
            "ladder": _sha(p["ladder"]),
            "plants": _sha(p["plants"]),
        },
        "anchor_audit": anchor_audit,
        "doc_key_audit": A.doc_key_audit(lists, anch),
        "widening": A.widening_causes(lists, anch, plants),
        "silver_span_audit": {
            "silver_chunks": len(silver_chunks),
            "span_whole": sum(1 for c in silver_chunks if c.span_whole is True),
            "span_split": sum(1 for c in silver_chunks if c.span_whole is False),
            "span_not_recorded": sum(1 for c in silver_chunks if c.span_whole is None),
        },
        "source_type_by_qid": {
            q.qid: q.source_type for q in pack if q.qid in {x.qid for x in lists}
        },
        "queries": len(lists),
        "kept_audit": {
            "queries": len(lists),
            "empty_lists": sum(1 for x in lists if not x.chunks),
            "defect_chunks": sum(1 for x in lists for v in S.list_views(x) if v is None),
            "duplicate_texts_in_a_list": sum(
                len(vs) - len(set(vs))
                for vs in ([v.view_id for v in S.list_views(x) if v is not None] for x in lists)
            ),
            "largest_list": max((len(x.chunks) for x in lists), default=0),
            # tables and lists the view flattens to one line before the judge sees them (ctxrel.view)
            "passages_with_line_structure": sum(
                1 for x in lists for c in x.chunks if has_line_structure(c.text)
            ),
        },
        "kept_chunks": sum(len(x.chunks) for x in lists),
        "planted_chunks": len(plants),
        "widened_plants": sum(1 for x in plants if x.widened),
        "ladder_items": {
            cls: sum(1 for it in ladder if it.cls == cls) for cls in ("g2", "g3", "random")
        },
        "views": len(views),
        "requests": len(reqs),
        "shards": a.shards,
        "requests_by_shard": by_shard,
    }
    p["plan"].write_text(json.dumps(plan, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"ctxrel plan queries={plan['queries']} kept_chunks={plan['kept_chunks']} "
        f"planted_chunks={plan['planted_chunks']} views={plan['views']} requests={plan['requests']} "
        f"(per namespace)"
    )
    return 0


def _live_judge(a: argparse.Namespace) -> Judge:  # pragma: no cover - live: only under an owner GO
    from km.common.config import load_config
    from km.common.llm import LLMClient

    cfg = load_config()
    llm = LLMClient(cfg, purpose="oi804-ctxrel-judge")
    return GatewayJudge(
        llm,
        model=a.model,
        enable_thinking=(a.thinking == "on"),
        identity_reader=lambda: serving_identity(a.model, cfg.llm_base_url, cfg.llm_api_key),
        max_tokens=a.max_tokens,
        width=a.width,
    )


def cmd_judge(a: argparse.Namespace, judge_factory: JudgeFactory | None) -> int:
    run = _load_run(a.run_root)
    p = _paths(a.run_root)
    if a.canary_queries:
        qids = CN.canary_qids(run["lists"], a.canary_queries, seed=int(run["plan"]["seed"]))
        views = {v.view_id: v for v in CN.canary_views(run["lists"], run["bad"], qids)}
    elif a.real_only:
        # the flag-list pass (an owner-bank run): the real kept lists alone, no planted arm and no ladder
        views = {v.view_id: v for v in _views(run["lists"], [], [])}
    else:
        views = {v.view_id: v for v in _views(run["lists"], run["bad"], run["ladder"])}
    if a.answers:
        views.update({v.view_id: v for v in _answer_views(D.load_answers(p["answers"]))})
    reqs = R.build_requests([views[k] for k in sorted(views)], T.load_templates())
    if a.stub:
        if judge_factory is None:
            raise SystemExit("--stub needs a judge factory (tests and rehearsals only)")
        judge = judge_factory(a)
    else:
        judge = _live_judge(a)  # pragma: no cover - live
    shard = None
    if a.shard:
        i, n = a.shard.split("/")
        shard = (int(i), int(n))
    try:
        rep = R.run_judging(
            judge,
            JudgementStore(p["store"]),
            reqs,
            namespace=a.namespace,
            seed=int(run["plan"]["seed"]),
            shard=shard,
            batch=a.batch,
        )
    except R.JudgeFailing as exc:
        print(f"ctxrel judge PAUSED namespace={a.namespace}: {exc}")
        return EXIT_JUDGE_PAUSED
    print(
        f"ctxrel judge namespace={rep.namespace} judge_id={rep.judge_id} requested={rep.requested} "
        f"in_shard={rep.in_shard} cached={rep.cached} judged={rep.judged} failed={rep.failed}"
    )
    return 0


def cmd_canary(a: argparse.Namespace) -> int:
    run = _load_run(a.run_root)
    qids = CN.canary_qids(run["lists"], a.canary_queries, seed=int(run["plan"]["seed"]))
    rep = CN.canary_report(
        store=JudgementStore(_paths(a.run_root)["store"]),
        lists=run["lists"],
        bad=run["bad"],
        plants=run["plants"],
        templates=T.load_templates(),
        judge_id=a.judge_id,
        namespace=a.namespace,
        qids=qids,
    )
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "canary.json").write_text(
        json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    lines = CN.canary_lines(rep)
    (a.out / "canary.txt").write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    for ln in lines:
        print(ln)
    return 0 if rep["verdict"] == "PROCEED" else EXIT_CANARY_STOP


def cmd_flags(a: argparse.Namespace) -> int:
    """The flag list from ONE namespace of the real arm: the questions whose kept list is empty or holds no chunk
    with a dual grade of 2 or above. A question with an ungraded chunk is listed as incomplete, never flagged and
    never dropped; any incomplete question makes the exit code 1 (re-run the judge step to resume)."""
    run = _load_run(a.run_root)
    lists: list[KeptList] = run["lists"]
    g = S.dual_grades(
        JudgementStore(_paths(a.run_root)["store"]),
        namespace=a.namespace,
        judge_id=a.judge_id,
        templates=T.load_templates(),
        view_ids=[v.view_id for v in _views(lists, [], [])],
    )
    scores = {x.qid: S.score_list(x, g) for x in lists}
    summ = S.summarise(scores, lists)
    incomplete = sorted(q for q, sc in scores.items() if not sc.complete and not sc.empty)
    rep = {
        "instrument": "ctxrel-flags-v1",
        "judge_id": a.judge_id,
        "namespace": a.namespace,
        "queries": summ["queries"],
        "scored": summ["scored"],
        "empty_kept": summ["empty_kept"],
        "incomplete": incomplete,
        "no_relevant_chunk": summ["no_relevant_chunk"],
        "mean_grade": summ["mean_grade"],
        "relevant_count_mean": summ["relevant_count_mean"],
    }
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "flags.json").write_text(
        json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    line = (
        f"ctxrel flags no relevant chunk: {len(rep['no_relevant_chunk'])} of {rep['queries']} questions "
        f"(empty kept list {rep['empty_kept']}; scored {rep['scored']}; incomplete {len(incomplete)}) "
        f"namespace {a.namespace} judge {a.judge_id}"
    )
    (a.out / "flags.txt").write_text(line + "\n", encoding="utf-8")
    print(line)
    return 0 if not incomplete else 1


def cmd_calibrate(a: argparse.Namespace) -> int:
    run = _load_run(a.run_root)
    kw: dict[str, Any] = {
        "lists": run["lists"],
        "bad": run["bad"],
        "plants": run["plants"],
        "ladder": run["ladder"],
        "templates": T.load_templates(),
        "judge_id": a.judge_id,
        "n_outer": a.n_outer,
        "n_inner": a.n_inner,
        "seed": int(run["plan"]["seed"]),
        # the judge-side C1 record: the silver chunks with their documents, and each question's source type
        "silver_chunks": (
            A.load_silver_chunks(_paths(a.run_root)["silver_chunks"])
            if _paths(a.run_root)["silver_chunks"].exists()
            else []
        ),
        "source_types": run["plan"].get("source_type_by_qid") or {},
    }
    path = _paths(a.run_root)["store"]
    first = C.calibrate(store=JudgementStore(path), **kw)
    second = C.calibrate(store=JudgementStore(path), **kw)
    C.write_artifacts(first, a.out)
    same = C.digest(first) == C.digest(second)
    (a.out / "determinism.txt").write_text(
        f"ctxrel determinism two calibrations of the frozen store: identical={same} "
        f"digest={C.digest(first)} store_sha256={_sha(path)}\n",
        encoding="utf-8",
    )
    print(f"ctxrel calibration verdict: {first['verdict']}")
    return 0 if same else 1


def cmd_distractor(a: argparse.Namespace) -> int:
    run = _load_run(a.run_root)
    p = _paths(a.run_root)
    answers = D.load_answers(p["answers"])
    # an answer's delivered block that is a kept chunk shares construct (1)'s view only when the QUESTION is the
    # same text: an answer captured for a reworded question would read no grade at all
    asked = {x.qid: x.query for x in run["lists"]}
    for ans in answers:
        if ans.qid in asked and normalise(ans.query) != normalise(asked[ans.qid]):
            raise SystemExit(
                f"{ans.qid}: the answer's question is not the kept list's question — the answers must be "
                "captured for the same question text as the kept lists (the view is the pair question, passage)"
            )
    silver: dict[str, set[str]] = {}
    if p["silver_chunks"].exists():
        for sc in A.load_silver_chunks(p["silver_chunks"]):
            silver.setdefault(sc.qid, set()).add(sc.chunk_id)
    templates = T.load_templates()
    # the known-bad arm's donor blocks: construct (1)'s planted chunks, already judged in both namespaces
    donors = D.donor_blocks(run["bad"], run["plants"])

    def grades() -> list[dict[str, float]]:
        store = JudgementStore(p["store"])
        return [
            D.grade_map(
                store,
                namespace=ns,
                judge_id=a.judge_id,
                templates=templates,
                answers=answers,
                donors=donors,
            )
            for ns in ("r0", "r1")
        ]

    def once() -> dict[str, Any]:
        g = grades()
        return D.calibrate(
            answers=answers,
            donors=donors,
            g0=g[0],
            g1=g[1],
            silver_ids={k: frozenset(v) for k, v in silver.items()},
            n_outer=a.n_outer,
            n_inner=a.n_inner,
            seed=int(run["plan"]["seed"]),
            profile=a.profile,
        )

    first, second = once(), once()
    D.write_artifacts(first, a.out)
    g0, g1 = grades()
    pooled = {v: (g0[v] + g1[v]) / 2.0 for v in sorted(set(g0) & set(g1))}
    for name, lines in D.audit_lines(answers, pooled, seed=int(run["plan"]["seed"])).items():
        (a.out / name).write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    same = C.digest(first) == C.digest(second)
    (a.out / "determinism.txt").write_text(
        f"distractor determinism two calibrations of the frozen inputs: identical={same} "
        f"digest={C.digest(first)} store_sha256={_sha(p['store'])} answers_sha256={_sha(p['answers'])} "
        f"segmentation {D.segmentation_text(first['segmentation'])}\n",
        encoding="utf-8",
    )
    print(f"distractor calibration verdict: {first['verdict']}")
    return 0 if same else 1


def main(argv: Sequence[str] | None = None, *, judge_factory: JudgeFactory | None = None) -> int:
    ap = argparse.ArgumentParser(description="ctxrel (OI-804) calibration workflow")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("plan")
    pl.add_argument("--kept", type=Path, required=True)
    pl.add_argument("--silver-chunks", type=Path, default=None)
    pl.add_argument(
        "--anchors", type=Path, default=None, help="JSON qid -> [docs]; default: the silver pack"
    )
    pl.add_argument("--pack", type=Path, default=SILVER_PACK)
    pl.add_argument("--run-root", type=Path, required=True)
    pl.add_argument("--seed", type=int, default=C.SEED)
    pl.add_argument("--share", type=float, default=0.5)
    pl.add_argument("--shards", type=int, default=1)
    pl.add_argument(
        "--max-anchor-miss-share",
        type=float,
        default=MAX_ANCHOR_MISS_SHARE,
        help="refuse above this share of anchored queries with no kept chunk in an anchor document",
    )

    jd = sub.add_parser("judge")
    jd.add_argument("--run-root", type=Path, required=True)
    jd.add_argument("--namespace", required=True)
    jd.add_argument("--shard", default=None, help="i/n")
    jd.add_argument("--batch", type=int, default=64)
    jd.add_argument(
        "--answers", action="store_true", help="also judge the delivered blocks of answers.jsonl"
    )
    jd.add_argument(
        "--stub", action="store_true", help="tests and rehearsals: the injected judge factory"
    )
    jd.add_argument(
        "--canary-queries",
        type=int,
        default=0,
        help="judge only a seeded N-query canary (real and planted lists) under a namespace of its own",
    )
    jd.add_argument(
        "--real-only",
        action="store_true",
        help="judge the real kept lists alone (the owner-bank flag-list pass: no planted arm, no ladder)",
    )
    jd.add_argument("--model", default=None)
    jd.add_argument("--thinking", choices=("on", "off"), default=None)
    jd.add_argument("--width", type=int, default=None)
    jd.add_argument("--max-tokens", type=int, default=None)

    cn = sub.add_parser("canary")
    cn.add_argument("--run-root", type=Path, required=True)
    cn.add_argument("--judge-id", required=True)
    cn.add_argument("--namespace", default="canary")
    cn.add_argument("--canary-queries", type=int, default=5)
    cn.add_argument("--out", type=Path, required=True)

    fl = sub.add_parser("flags")
    fl.add_argument("--run-root", type=Path, required=True)
    fl.add_argument("--judge-id", required=True)
    fl.add_argument("--namespace", required=True)
    fl.add_argument("--out", type=Path, required=True)

    for name in ("calibrate", "distractor"):
        cp = sub.add_parser(name)
        cp.add_argument("--run-root", type=Path, required=True)
        cp.add_argument("--judge-id", required=True)
        cp.add_argument("--out", type=Path, required=True)
        cp.add_argument("--n-outer", type=int, default=200)
        cp.add_argument("--n-inner", type=int, default=1000)
        if name == "distractor":
            cp.add_argument(
                "--profile",
                choices=("v1", "v2"),
                default=None,
                help="force this citation-check profile for the segmentation (default: the one km.toml ships; "
                "either way it is recorded)",
            )

    a = ap.parse_args(argv)
    if a.cmd == "plan":
        return cmd_plan(a)
    if a.cmd == "judge":
        if not a.stub:
            missing = [
                f"--{k.replace('_', '-')}"
                for k in ("model", "thinking", "width", "max_tokens")
                if getattr(a, k) is None
            ]
            if missing:
                ap.error(
                    "a live judge run states its judge: missing "
                    + ", ".join(missing)
                    + " (no default judge, no default thinking state, no default fan-out)"
                )
        if a.canary_queries and a.namespace in CN.RESERVED_NAMESPACES:
            ap.error(
                f"a canary runs under a namespace of its own, never {a.namespace!r} "
                "(its judgements are not reused by the calibration)"
            )
        return cmd_judge(a, judge_factory)
    if a.cmd == "canary":
        return cmd_canary(a)
    if a.cmd == "flags":
        return cmd_flags(a)
    if a.cmd == "calibrate":
        return cmd_calibrate(a)
    return cmd_distractor(a)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
