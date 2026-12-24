"""Two checks of an INSTALLED kmeval, run after a publish (docs/runbooks/kmeval-republish.md).

``python -m kmeval.deploycheck free`` — no model, nothing billed: every installed pack that a new run would
use goes
through the REAL runner, km tree and scorers against a stub candidate and a stub judge, in a throwaway store.
It proves that kmeval knows every request the pinned km tree sends (no ``unknown`` step, no broken wire
invariant), that
the stored calls name the candidate everywhere, and that every item is delivered and scored. The scores mean
nothing.

``python -m kmeval.deploycheck judge`` — BILLED AND EXTERNAL: one extraction and one answer judgement on two
synthetic
sentences through the installed judge client and the service's own judge settings. At most 4 sends (a reply
that does
not fit the schema is asked again once), no retry after a transport failure, nothing written to the store.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

EXTRACT_PAYLOAD: dict[str, Any] = {
    "chunk": {
        "chunk_id": "c1",
        "language": "en",
        "section": "Spec",
        "text": "Pump P-1 has a rated flow of 120 m3/h.",
    },
    "facts": [],
    "claims": [
        {
            "claim": 0,
            "entity": "P-1",
            "attribute": "rated flow",
            "value_raw": "120 m3/h",
            "unit": "m3/h",
            "polarity": "affirms",
            "modality": "specification",
            "scope": {},
            "quote": "rated flow of 120 m3/h",
        }
    ],
}
GENERATE_VIEW: dict[str, Any] = {
    "question": "What is the rated flow of pump P-1?",
    "question_language": "en",
    "target_language": "en",
    "answerable": True,
    "checklist": [
        {"id": "F1", "fact": "Pump P-1 has a rated flow of 120 m3/h", "evidence": "rated flow of 120 m3/h"}
    ],
    "sources": [
        {"cite": 1, "kind": "chunk", "title": "Spec", "text": "Pump P-1 has a rated flow of 120 m3/h."}
    ],
    "unresolved": [],
    "answer": "Pump P-1 has a rated flow of 120 m3/h [1].",
    "statements": [{"id": "S1", "text": "Pump P-1 has a rated flow of 120 m3/h", "cites": [1]}],
}


def check_judge(expect: str, client: Any = None) -> int:
    from kmeval.judge.client import judge_from_env
    from kmeval.scoring import extract, generate

    c = client or judge_from_env({k: v for k, v in os.environ.items() if k != "KMEVAL_DB"})
    if c is None:
        print("FAIL: KMEVAL_JUDGE_BASE_URL is not set")
        return 2
    c.max_retries = 0
    rx = c.judge_many(
        [extract.judge_request("deploycheck-x", EXTRACT_PAYLOAD, bypass_cache=True)], extract.ExtractJudgement
    )[0]
    rg = c.judge_many(
        [generate.judge_request("deploycheck-g", GENERATE_VIEW, bypass_cache=True)], generate.GenerateVerdict
    )[0]
    good_x = rx.verdict is not None and [x.label for x in rx.verdict.claims] == ["S"]
    good_g = (
        rg.verdict is not None
        and [x.label for x in rg.verdict.statements] == ["supported"]
        and [x.label for x in rg.verdict.checklist] == ["covered"]
    )
    for name, r, good in (("extract", rx, good_x), ("generate", rg, good_g)):
        print(
            f"{name}: expected labels {'yes' if good else 'NO'}; sends {r.attempts}; "
            f"stop {list(r.stop_reasons)}; usage {r.usage}; error {r.error_kind} {r.error}"
        )
    print(f"judge {c.judge_id}; drift {sorted(c.identity_drift)}")
    ok = good_x and good_g and expect in str(c.judge_id) and not c.identity_drift
    print("PASS" if ok else f"FAIL (the judge id must name {expect!r})")
    return 0 if ok else 1


def check_free(packs_dir: Path, snapshot: Path, keep: Path | None = None) -> int:
    from kmeval import db
    from kmeval.api.deps import PackStore, Settings
    from kmeval.capture import invariants
    from kmeval.packs import AdjudicationItem, Pack
    from kmeval.runner import daemon
    from kmeval.testing import StubServer
    from kmeval.testing.stub_judge import StubJudge
    from kmeval.testing.stub_llm import SERVED_NAME

    store = PackStore(packs_dir)
    chosen = {s: p for s in ("extract", "generate", "adjudication") if (p := store.newest(s)) is not None}
    if not chosen:
        print(f"FAIL: no pack under {packs_dir}")
        return 2
    # a suite left out of the last publish keeps its earlier pack, which this km cannot run (the API refuses
    # it too)
    newest = max(chosen.values(), key=lambda p: p.manifest.version).manifest
    pin = Settings.from_env().pinned_sha() or newest.km_sha
    for suite in [s for s, p in chosen.items() if not p.manifest.accepts(pin)]:
        p = chosen.pop(suite)
        built = f"{p.manifest.pack_id} was built for km {p.manifest.km_sha[:12]}"
        print(f"{suite}: NOT CHECKED, its newest pack {built}")
    if not chosen:
        print(f"FAIL: no pack for the installed km {pin[:12]}")
        return 2
    tmp = keep or Path(tempfile.mkdtemp(prefix="kmeval-deploycheck-"))
    (tmp / "db").mkdir(parents=True, exist_ok=True)
    for d in ("runs", "keys"):
        (tmp / d).mkdir(exist_ok=True)
    root, bad = "Stub/Deploycheck", 0
    with StubServer(root=root, max_model_len=131072) as llm, StubJudge() as judge:
        os.environ.update(
            KMEVAL_DB=str(tmp / "db" / "k.sqlite"),
            KMEVAL_RUNS=str(tmp / "runs"),
            KMEVAL_KEYS=str(tmp / "keys"),
            KMEVAL_PACKS=str(packs_dir),
            KMEVAL_SNAPSHOT=str(snapshot),
            KMEVAL_JUDGE_BASE_URL=judge.base_url + "/v1",
            KMEVAL_JUDGE_API_KEY="stub",
        )
        os.environ.pop("KMEVAL_JUDGE_KEY_FILE", None)
        conn = db.connect(tmp / "db" / "k.sqlite")
        with db.tx(conn):
            conn.execute(
                "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url,"
                " candidate_model, suites, pack_ids, km_sha, concurrency) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "check", db.now(), "queued", "stub", "none", llm.base_url + "/v1", SERVED_NAME,
                    json.dumps(list(chosen)), json.dumps({s: p.manifest.pack_id for s, p in chosen.items()}),
                    pin[:12], 4,
                ),
            )  # fmt: skip
        status = daemon.drive_run(conn, "check", poll_s=0.2)
        for suite, p in chosen.items():
            calls = [
                dict(r)
                for r in conn.execute("SELECT * FROM calls WHERE run_id='check' AND suite=?", (suite,))
            ]
            steps: dict[str, int] = {}
            for c in calls:
                steps[c["step"]] = steps.get(c["step"], 0) + 1
            items = conn.execute(
                "SELECT status, COUNT(*) n FROM item_status WHERE run_id='check' AND suite=? GROUP BY 1",
                (suite,),
            ).fetchall()
            scored = conn.execute(
                "SELECT COUNT(*), COUNT(score) FROM item_results WHERE suite=?", (suite,)
            ).fetchone()
            broken = sorted({v.rule for v in invariants.check_calls(calls)})
            foreign = 0
            if suite == "generate":
                for r in conn.execute(
                    "SELECT output FROM item_status WHERE suite='generate' AND output NOT NULL"
                ):
                    prompts = json.loads(r["output"])["prompts"]
                    foreign += any(x["model_root"] not in (None, root) for x in prompts)
            not_done = sum(r["n"] for r in items if r["status"] != "done")
            # the adjudication pack's canary pairs are reported apart and carry no score by design
            canaries = sum(
                len(i.pairs) for i in Pack(p.path).items if isinstance(i, AdjudicationItem) and i.canary
            )
            ok = (
                calls
                and not broken
                and not not_done
                and not foreign
                and scored[0] - canaries == scored[1] > 0
            )
            bad += not ok
            print(
                f"{suite}: {'ok' if ok else 'FAIL'}; pack {p.manifest.pack_id} (km {p.manifest.km_sha[:12]});"
                f" items { {r['status']: r['n'] for r in items} };"
                f" units scored {scored[1]} of {scored[0] - canaries};"
                f" calls {len(calls)} {dict(sorted(steps.items()))}; broken invariants {broken};"
                f" answers on another model's prompt {foreign}"
            )
        conn.close()
    ok = status == "complete" and not bad
    print(f"run {status}; {'PASS' if ok else f'FAIL (kept in {tmp})'}")
    if ok and keep is None:
        shutil.rmtree(tmp)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kmeval.deploycheck")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("free")
    f.add_argument("--packs", type=Path, default=Path(os.environ.get("KMEVAL_PACKS", "/srv/kmeval/packs")))
    f.add_argument(
        "--snapshot", type=Path, default=Path(os.environ.get("KMEVAL_SNAPSHOT", "/srv/kmeval/km.toml"))
    )
    f.add_argument("--keep", type=Path, help="run in this directory and leave it")
    j = sub.add_parser("judge")
    j.add_argument("--expect", default="claude-opus-5-6", help="what the judge id must name")
    a = ap.parse_args(argv)
    return check_judge(a.expect) if a.cmd == "judge" else check_free(a.packs, a.snapshot, a.keep)


if __name__ == "__main__":
    sys.exit(main())
