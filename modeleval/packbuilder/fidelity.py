"""Are kmeval's requests production's? Every pack item, both ways, compared body by body (dev box; no model).

    ... python -m packbuilder.fidelity packs   --gold <packs/local-only> [--link <L3d dir>] --out <dir>
    ... python -m packbuilder.fidelity kmeval  --out <dir>
    ... python -m packbuilder.fidelity extract | generate --out <dir>
    ... python -m packbuilder.fidelity adjudication --gold <...> --bundle <source bundle> --out <dir>
    ... python -m packbuilder.fidelity compare --out <dir>

``kmeval`` drives the real daemon and worker over the packs. The other three send the same items through
PRODUCTION'S OWN entry points, with production's own km.toml and stated model:

* ``extract``: ``ExtractHandler.prepare``, one document a call;
* ``generate``: ``POST /ask`` of the real API (its route, step 0, the turn, the title thread, the store's
  numbering and persist) on a km_test database; only retrieval is answered from the item. This proves the
  draft, the second try and the title. The keyword, translation, router and map calls sit INSIDE retrieval,
  so here they come from kmeval's own ``run_secondary`` in both arms: for them the check shows only that the
  run's km.toml and the transport change nothing, not that production would send them;
* ``adjudication``: each batch is laid in ONE store of a km_test database and planned by ``plan.plan_pairs``,
  which reads the rows, packs the pairs and asks (the merging pairs are read back from their former rows, so
  the frozen pack is proved too).

What kmeval adds on the wire (``stream_options`` on a streamed call) is not in the recorded body, so it is not
compared: it is declared in D-conv and tested in ``tests/test_capture_stream.py``.

All arms meet the same stub, whose faults are keyed by a request's content (an uncited draft, a short batch,
a cut or broken extraction), so repairs and re-asks are compared as well. ``compare`` lists every difference.
The only ones allowed are :data:`ALLOWED`; anything else ends with exit code 1. Bodies hold corpus text:
``--out`` is under local-only/.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tomllib
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from kmeval.fingerprint import FaultyStub, stub_run
from kmeval.packs import Pack
from kmeval.testing import stub_llm as S
from packbuilder import build_adjudication as BA
from packbuilder import build_link as BL
from packbuilder import link_store as LS

SUITES = ("extract", "generate", "adjudication")
PROD_ROOT = "Qwen/Qwen4-35B-A3B-FP8"
#: What a km.toml states for km-generate's or km-adjudication's phase. Answers are written while the
#: retrieval models are served; the link stage runs in an ingest.
PHASE = {"extract": "ingestion", "generate": "retrieval", "adjudication": "ingestion"}
#: (step, field) -> why the two may differ there.
ALLOWED = {
    ("compose-point", "temperature"): "D1",
    ("compose-synth", "temperature"): "D1",
    ("compose-regen", "temperature"): "D1",
    # in an ingest the link stage's endpoint is km-extract-1; kmeval names the job's own alias, and both are
    # rewritten to the candidate's name
    ("adj-pass1", "model"): "phase",
    ("adj-verifier", "model"): "phase",
    ("adj-hypernym", "model"): "phase",
}


# ----------------------------------------------------------------------------------------------- packs


def make_packs(gold: Path, link: Path | None, out: Path) -> None:
    """The packs ``publish`` writes. Pairs that have no labels yet are packed under their former ones: a
    request does not depend on a label, and such a pack never leaves this directory."""
    from packbuilder.publish import publish

    tmp = out / "gold"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for d in ("L3a", "L3b", "L3c"):
        (tmp / d).symlink_to((gold / d).resolve())
    src = link or gold / "L3d"
    if (src / BL.ITEMS).is_file():
        (tmp / "L3d").symlink_to(src.resolve())
    else:
        (tmp / "L3d").mkdir()
        main, canaries = (BL.load_pairs(src / n) for n in ("pairs.jsonl", "canary-pairs.jsonl"))
        items = [*BL.batches(main, canary=False), *BL.batches(canaries, canary=True)]
        BL._write(tmp / "L3d" / BL.ITEMS, [i.model_dump(mode="json") for i in items])
        report = json.loads((src / "pairs-report.json").read_text(encoding="utf-8"))
        report |= {"kept": {}, "budget_output_tokens": BL.budget_tokens(items)}
        (tmp / "L3d" / BL.REPORT).write_text(json.dumps(report), encoding="utf-8")
    shutil.rmtree(out / "packs", ignore_errors=True)
    res = publish("0" * 12, out / "packs", version=0, gold=tmp, fingerprint=False, check_pairs=False)
    print(json.dumps(res, indent=1))


def _packs(out: Path) -> dict[str, Path]:
    return {s: next((out / "packs").glob(f"kmeval-{s}-*")) for s in SUITES}


# ----------------------------------------------------------------------------------------- kmeval's arm


def kmeval_arm(out: Path) -> None:
    d = out / "kmeval"
    ids = {s: json.loads((p / "MANIFEST.json").read_text())["pack_id"] for s, p in _packs(out).items()}
    with stub_run(out / "packs", ids, d, BA.REPO) as (conn, _wire, _judged):
        with (d / "bodies.jsonl").open("w", encoding="utf-8") as f:
            for r in conn.execute("SELECT suite, item_id, step, request FROM calls ORDER BY id"):
                f.write(json.dumps([r["suite"], r["item_id"], r["step"], json.loads(r["request"])]) + "\n")


# ------------------------------------------------------------------------------------ production's arms


class Recorder:
    """The bodies the stub got, by item, with kmeval's step names (the classifier is not under test here)."""

    def __init__(self, stub: S.StubServer, path: Path, suite: str) -> None:
        from kmeval.capture import classify

        self.stub, self.suite, self.seen = stub, suite, 0
        self.f = path.open("w", encoding="utf-8")
        self.step = lambda b: classify.classify(str(b.get("model")), b)

    def flush(self, item_id: str) -> None:
        got = self.stub.requests
        for b in got[self.seen :]:
            self.f.write(json.dumps([self.suite, item_id, self.step(b), b]) + "\n")
        self.seen = len(got)


def production(suite: str, out: Path, gold: Path | None, bundle: Path | None) -> None:
    from kmeval.capture import identity

    d = out / "prod"
    d.mkdir(parents=True, exist_ok=True)
    with FaultyStub(root=PROD_ROOT, max_model_len=131072) as stub:
        os.environ.pop("KM_DISPATCH_URL", None)
        os.environ.update(
            KM_LLM_BASE_URL=stub.base_url + "/v1",
            KM_LLM_API_KEY="x",
            KM_GATEWAY_LEDGER_DIR=str(d / "ledger"),
            KM_TOML=str(BA.REPO / "km.toml"),
            KM_SYSTEM_PHASE=PHASE[suite],
        )
        record = identity.write_model_map(d / f"map-{suite}.json", PROD_ROOT, 131072)
        os.environ[identity.MODEL_MAP_ENV] = str(record)
        from km.common import config as kc

        kc._parse_env_file = lambda _p: {}  # never /etc/km/env: the production database and dispatcher
        rec = Recorder(stub, d / f"{suite}.jsonl", suite)
        pack = Pack(_packs(out)[suite])
        if suite == "extract":
            _extract(pack, rec, d)
        elif suite == "generate":
            _generate(pack, rec, d)
        else:
            assert gold is not None and bundle is not None, "adjudication needs --gold and --bundle"
            _adjudication(pack, rec, gold, bundle)
        print(suite, "requests", len(stub.requests))


def _config() -> Any:
    from km.common.config import load_config

    cfg = load_config(env_file=Path("/nonexistent/x"))
    assert not cfg.dispatch_url
    return cfg


def _extract(pack: Pack, rec: Recorder, d: Path) -> None:
    import contextlib

    import km.claims.extract as X
    import km.common.db as kdb
    from km.claims import unit_extract
    from km.common.llm import LLMClient
    from km.orchestrator.core import Job, StageContext

    cfg = _config()
    cfg.toml["extraction"]["claim_capture_dir"] = str(d / "capture")  # a file's place only

    class NoStore:
        def connect(self) -> Any:
            return contextlib.nullcontext(None)

    ext = X._ext_cfg(cfg)
    for it in pack.items:
        chunks = [
            X.ExtractChunk(**{**c.model_dump(), "chunk_id": uuid.UUID(c.chunk_id)})
            for c in sorted(it.chunks, key=lambda c: c.seq)
        ]
        doc = X.ExtractDoc(
            doc_id=uuid.UUID(it.doc_id),
            sha256=it.doc_sha256,
            source_type=it.source_type,
            reference_plane=it.source_type in tuple(ext["reference_plane_source_types"])
            and unit_extract.reference_plane_prompt(ext),
            chunks=chunks,
            known_attributes=[dict(a) for a in it.known_attributes],
            known_concepts=None,
        )
        canon = " " * it.canon_base + it.canon_text
        with (
            mock.patch.object(kdb, "get_engine", lambda *a, **k: NoStore()),
            mock.patch.object(X, "load_extract_doc", lambda *a, _d=doc, **k: _d),
            mock.patch.object(X, "canon_paths", lambda *a: (None, None)),
            mock.patch.object(X, "read_canon_file", lambda _p, _c=canon: _c),
        ):
            ctx = StageContext(
                config=cfg,
                llm=LLMClient(config=cfg),
                derived_dir=d / "derived",
                raw_dir=d / "raw",
                heartbeat=lambda: None,
            )
            job = Job(job_id=0, stage="extract", doc_id=doc.doc_id, payload={}, attempts=1, priority=5)
            X.ExtractHandler().prepare(job, ctx)
        rec.flush(it.item_id)


def _cite_block(b: Any) -> Any:
    from km.retrieval.composer import CiteBlock

    return CiteBlock(
        cite_id=0,  # production numbers a chunk by its rank here and again in the turn
        chunk_id=uuid.UUID(b.chunk_id),
        doc_id=uuid.UUID(b.doc_id),
        text=b.text,
        doc_title=b.doc_title,
        source_type=b.source_type,
        language=b.language,
        page=b.page if b.visual else None,
        char_start=b.char_start,
        char_end=b.char_end,
        visual=b.visual,
    )


def _generate(pack: Pack, rec: Recorder, d: Path) -> None:
    from types import SimpleNamespace

    import km.api.ask as route
    import km.retrieval.ask as A
    import sqlalchemy as sa
    from fastapi.testclient import TestClient
    from km.api import app as app_module
    from km.api.auth import UserCtx
    from km.api.deps import require_user
    from km.common.db import get_engine
    from km.common.llm import LLMClient
    from km.retrieval.trace import TraceRecord
    from km.retrieval.types import PageRef, SynthContext

    from kmeval.suites.base import SuiteContext
    from kmeval.suites.generate.secondary import run_secondary

    cfg = _config()
    with get_engine("api").connect() as conn:
        LS.assert_test_database(conn)
    llm = LLMClient(config=cfg)
    now: dict[str, Any] = {}

    def retrieved(_e: Any, _c: Any, _l: Any, query: str, **_k: Any) -> Any:
        return SimpleNamespace(query=query, query_language=now["item"].question_language, selected=()), []

    def synthesis(*_a: Any) -> Any:
        pages = tuple(
            PageRef(uuid.UUID(p.page_id), p.kind, p.title, p.markdown, 1, None, None)
            for p in now["item"].pages
        )
        return SynthContext(pages, (), (), (), False) if pages else None

    def trace(_c: Any, result: Any, **_k: Any) -> Any:
        return TraceRecord("kmeval", result.query, result.query_language, {}, {}, [])

    user = UserCtx(user_id="kmeval", display="kmeval", role="user", can_adjudicate=False)
    app = app_module.app
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[route.request_llm] = lambda: llm
    # retrieval, and what is computed from its pool; the store's own work in a turn is real
    seams = {
        "point_retrieval": retrieved,
        "_route_decision": lambda *_a: (None, None),
        "point_blocks": lambda *_a: [_cite_block(b) for b in now["item"].blocks],
        "synthesis_context": synthesis,
        "trace_record": trace,
        "tier3_stage": lambda _e, _c, _l, _r, blocks: (None, blocks, frozenset()),
        "coverage_line_enabled": lambda _t: False,
    }
    with mock.patch.multiple(A, **seams), mock.patch.object(app_module, "load_config", lambda: cfg):
        client = TestClient(app)
        for it in pack.items:
            now["item"] = it
            body: dict[str, Any] = {"query": it.question}
            if it.target_language != it.question_language:
                body["answer_language"] = it.target_language
            r = client.post("/ask", json=body)
            assert r.status_code == 200 and "event: final" in r.text, (it.item_id, r.status_code)
            small = it.model_copy(update={"secondary": [x for x in it.secondary if x != "title"]})
            ctx = SuiteContext(cfg=cfg, llm=llm, item_dir=d, run_id="p")
            run_secondary(small, ctx.llm, ctx.cfg)
            rec.flush(it.item_id)
    with get_engine("api").begin() as conn:
        LS.assert_test_database(conn)
        mine = {"u": "kmeval"}
        traces = "SELECT trace_id FROM km.retrieval_traces WHERE user_id = :u"
        convs = "SELECT conversation_id FROM km.conversations WHERE user_id = :u"
        for sql in (
            "UPDATE km.retrieval_traces SET answer_id = NULL WHERE user_id = :u",
            f"DELETE FROM km.answers WHERE trace_id IN ({traces})",
            f"DELETE FROM km.conversation_sources WHERE conversation_id IN ({convs})",
            "DELETE FROM km.retrieval_traces WHERE user_id = :u",
            "DELETE FROM km.conversations WHERE user_id = :u",
        ):
            conn.execute(sa.text(sql), mine)


def _adjudication(pack: Pack, rec: Recorder, gold: Path, bundle_dir: Path) -> None:
    from km.common.llm import LLMClient

    cfg = _config()
    toml = tomllib.loads((BA.REPO / "km.toml").read_text(encoding="utf-8"))
    toml["system"]["phase"] = PHASE["adjudication"]
    toml["graph"]["link"]["names"] = "each"  # the batch is the pack's (suites.adjudication.run.link_toml)
    rows = {p.pair_key: p for _l, p in BL.pool(bundle_dir, gold, BA.GOLD_ROOT)}
    rows |= {p.item_id: p for i in Pack(gold / "L3c" / "packs" / BL.CANARY_PACK).items for p in i.pairs}
    want = {c["doc_sha256"] for p in rows.values() for w in ("left", "right") for c in p.row[w]["claims"]}
    bundle = LS.Bundle(bundle_dir, want)
    db = BL.engine()
    llm = LLMClient(config=cfg)
    for it in pack.items:
        with BL.test_store(db) as conn:
            attribute = LS.attribute(conn)
            seeded = [
                LS.seed(
                    conn, bundle, (rows.get(p.item_id) or rows[p.pair_key]).row, it.language, toml, attribute
                )
                for p in it.pairs
            ]
            plan = BL.plan_store(conn, seeded, toml, llm)
            assert plan.counts["asked"] == len(it.pairs), (it.item_id, dict(plan.counts))
        rec.flush(it.item_id)


# --------------------------------------------------------------------------------------------- compare


def _load(paths: Iterator[Path]) -> dict[tuple[str, str], list[tuple[str, dict[str, Any]]]]:
    out: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for p in paths:
        for line in p.read_text(encoding="utf-8").splitlines():
            suite, item, step, body = json.loads(line)
            out[(suite, item)].append((step, body))
    return out


def differences(
    ours: list[tuple[str, dict[str, Any]]], theirs: list[tuple[str, dict[str, Any]]]
) -> Iterator[tuple[str, str]]:
    """(step, field) of every difference between two items' calls. Calls are paired by their messages, in
    order; a call without a partner is a difference in ``messages``."""

    def key(body: Mapping[str, Any]) -> str:
        return json.dumps(body["messages"], sort_keys=True, ensure_ascii=False)

    left: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for step, body in theirs:
        left[key(body)].append((step, body))
    for step, body in ours:
        if not left[key(body)]:
            yield step, "messages (kmeval only)"
            continue
        _s, other = left[key(body)].pop(0)
        yield from ((step, f) for f in sorted({*body, *other}) if body.get(f) != other.get(f))
    yield from ((step, "messages (production only)") for rest in left.values() for step, _b in rest)


def compare(out: Path) -> int:
    ours = _load(iter([out / "kmeval" / "bodies.jsonl"]))
    theirs = _load(out / "prod" / f"{s}.jsonl" for s in SUITES)
    bad = 0
    for suite in SUITES:
        items = sorted({k for k in (*ours, *theirs) if k[0] == suite})
        diff = Counter(d for k in items for d in differences(ours.get(k, []), theirs.get(k, [])))
        steps = Counter(step for k in items for step, _b in ours.get(k, []))
        n_ours, n_theirs = (sum(len(x.get(k, [])) for k in items) for x in (ours, theirs))
        refused = {d: n for d, n in diff.items() if d not in ALLOWED}
        # an answer's calls follow one another (the title thread runs beside them); the other two suites send
        # several at once, so there the order is not production's to fix
        order = suite == "generate" and sum(
            [b["messages"] for s, b in ours.get(k, []) if s != "title"]
            != [b["messages"] for s, b in theirs.get(k, []) if s != "title"]
            for k in items
        )
        bad += bool(refused) or n_ours != n_theirs or bool(steps["unknown"]) or bool(order)
        print(f"{suite}: {len(items)} items, calls {n_ours} / {n_theirs}, {dict(sorted(steps.items()))}")
        print(
            f"  allowed differences {[(*d, n, ALLOWED[d]) for d, n in sorted(diff.items()) if d in ALLOWED]}"
        )
        print(f"  other differences {sorted(refused.items())}; items in another order {int(order)}")
    print("FIDELITY", "FAIL" if bad else "PASS")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.fidelity")
    ap.add_argument("cmd", choices=("packs", "kmeval", *SUITES, "compare"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--gold", type=Path, help="packs, adjudication: packs/local-only of the main checkout")
    ap.add_argument("--bundle", type=Path, help="adjudication: the frozen source bundle")
    ap.add_argument("--link", type=Path, help="packs: the build_link directory (default <gold>/L3d)")
    a = ap.parse_args(argv)
    out = BA.require_local_only(a.out)
    if a.cmd == "packs":
        make_packs(a.gold, a.link, out)
    elif a.cmd == "kmeval":
        kmeval_arm(out)
    elif a.cmd == "compare":
        return compare(out)
    else:
        production(a.cmd, out, a.gold, a.bundle)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
