"""OI-744 step B — the CLONE DRIVER + the reading CLI (PLAN-oi744-r4 section 5; lane G3SB, session 136).

``run``: one in-process production ``run_ask`` per (question, arm), QUESTION-MAJOR with arms interleaved, on a CLONE only (run_ask
persists a trace and an answer: a ``km`` / ``km_test`` / unset DSN refuses, and ``current_database()`` must equal --expect-db).
Arms are FULL pin sets (tier3read.arms; km.toml drift refuses, exit 4); seams (tier3read.seams) patch the bindings run_ask calls.
Width k = resolve_fanout_width over the four aliases run_ask crosses (OI-390; logged with the peak in-flight count — in the
retrieval phase the dispatcher is observe-only, so k is the only bound). The question's keyword draw is drawn ONCE (one
production call) and FROZEN for every arm (claimvalue's frozen-draw seam), persisted to local-only/draws.jsonl so the L3 re-run
re-uses it (``--draws-from``). CALL CAP (G10RUN F2): before each submit the driver counts the GATEWAY LEDGER under this leg's
KM_GATEWAY_LEDGER_DIR (final km-generate records) + a per-ask reservation for every ask in flight and STOPS SUBMITTING at
``--call-cap`` (the leg then exits 6, "halted"). TIMEOUT (R-136-32): the code's km-generate default read timeout (gateway + 100 s)
must be >= 1900 s or the leg refuses (exit 4); the value is in the leg record. ``--stub``: the same loop, seams and recording on a
synthetic world (tier3read.stub: stub DB blocks, stub LLM, the REAL tier3 planner / parser) — zero model calls, no DB.

Other subcommands (all model-free): ``pack`` (pilot / main pack from the L1 run root + controls), ``c1-audit`` (whitespace-codepoint
audit of the grading view on REAL answers), ``stage-grade`` / ``fold-grades`` (the tier-3 cited-view grading fork), ``pilot``
(separation rule + r07 estimates), ``rerun`` (L3 check), ``verdict`` (t3-v3a on the main leg).
Text-bearing outputs sit under ``<run-root>/local-only/``; the committed leg record carries counts, shas and fan-out only.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import random
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tier3read import arms as A  # noqa: E402
from tier3read import seams as S  # noqa: E402

USER_ID = "eval-s136t3"
FOUR_ALIASES = ("km-embed-text-retrieval", "km-embed-visual-retrieval", "km-rerank", "km-generate")
MIN_GEN_TIMEOUT_S = 1900.0
#: km-generate calls reserved per in-flight ask for the cap: keyword (frozen: 0) + router + composer + one regen = 3, plus the
#: tier-3 map calls on an ON-shaped arm (at most tier3_max_map_calls). A RESERVATION, never a model of the mean (q07 1.7336).
RESERVE_BASE = 3
EXIT_REFUSED, EXIT_UNIT_ERRORS, EXIT_HALTED = 4, 3, 6
EXIT_CAP_SPENT = (
    8  # the measurement-wide km-generate spend leaves no remaining cap (G3SB pilot review MAJOR-2)
)
EXIT_STAGE_REFUSED = 7  # stage-grade could not build the grading set (counts printed); a NO READING class, repaired + re-staged


def check_gen_timeout(gen_timeout: tuple[float, bool]) -> None:
    """R-136-32 (G3SB pilot review MINOR-3): the km-generate default read timeout must be ANCHORED on the gateway's own
    /model/info reading AND >= MIN_GEN_TIMEOUT_S. The unanchored fallback (GENERATING_DEFAULT_FALLBACK_S = 1900, anchored False)
    equals the floor exactly, so the floor alone could never refuse it."""
    if gen_timeout[1] is not True:
        raise A.Unpinned(
            "km-generate default read timeout is UNANCHORED (the gateway /model/info was unreadable; R-136-32)"
        )
    if float(gen_timeout[0]) < MIN_GEN_TIMEOUT_S:
        raise A.Unpinned(
            f"km-generate default read timeout {gen_timeout[0]} < {MIN_GEN_TIMEOUT_S} s (R-136-32)"
        )


def reserve_for(arm: str) -> int:
    on = A.ARMS[arm].redesign["tier3_mode"] != "off"
    return RESERVE_BASE + (A.bounds()["tier3_max_map_calls"] if on else 0)


# ------------------------------------------------------------------------------------------------ pure helpers


def cv_block(block: Any) -> dict[str, Any]:
    """A delivered citation block (v1 CiteBlock or CiteBlockV2) -> its recorded fields (text kept: local-only rows)."""
    return {
        "cite_id": int(block.cite_id),
        "kind": str(getattr(block, "kind", "chunk")),
        "ref_id": str(getattr(block, "ref_id", None) or getattr(block, "chunk_id", "")),
        "title": str(getattr(block, "title", None) or getattr(block, "doc_title", "") or ""),
        "text": getattr(block, "text", None),
        "doc_id": (str(block.doc_id) if getattr(block, "doc_id", None) else None),
    }


def draw_to_json(d: Any) -> dict[str, Any]:
    return dataclasses.asdict(d)


def draw_from_json(o: Mapping[str, Any]) -> Any:
    from km.retrieval.keyword_llm import KeywordDraw

    o = dict(o)
    if o.get("translations") is not None:
        o["translations"] = {int(k): v for k, v in o["translations"].items()}
    o["targets"] = tuple(o.get("targets") or ())
    return KeywordDraw(**o)


def question_major(qids: Sequence[str], arms: Sequence[str]) -> list[tuple[str, str]]:
    return [(q, a) for q in qids for a in arms]


def refuse_dsn(dsn: str) -> None:
    name = dsn.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    if name in ("km", "km_test", ""):
        raise A.Unpinned(
            "refusing a DSN naming `km` / `km_test` (or none): run_ask persists traces and answers"
        )


def ledger_km_generate(root: Path) -> int:
    """Final km-generate records under ``root`` (the leg's KM_GATEWAY_LEDGER_DIR), every purpose — the cap's count."""
    from km.common import gateway_ledger

    gateway_ledger.flush()
    return sum(
        1
        for r in gateway_ledger.read(root)
        if r.get("final") is True and r.get("model") == "km-generate"
    )


def read_registry(path: Path) -> tuple[list[Path], dict[tuple[str, str], int]]:
    """The measurement-wide spend registry: a bare line is a REGISTERED run root; a ``LEG<TAB><root><TAB><leg><TAB><calls>`` line is
    a LEG-OK figure the runline appended (r5 review MINOR-1 (iii): a figure survives its root). -> (roots, {(root, leg): calls})
    with the root resolved; the largest figure wins when a leg was recorded twice."""
    roots: list[Path] = []
    figs: dict[tuple[str, str], int] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if line.startswith("LEGOPEN\t"):
            continue  # r7 (r6 review MAJOR-2): an OPEN marker, read by read_registry_opens
        if line.startswith("LEG\t"):
            parts = line.split("\t")
            if len(parts) != 4 or not parts[3].strip().isdigit():
                raise ValueError(f"registry {path}: malformed LEG line {line!r}")
            k = (str(Path(parts[1]).resolve()), parts[2])
            figs[k] = max(figs.get(k, 0), int(parts[3]))
        else:
            roots.append(Path(line.strip()))
    return roots, figs


def read_registry_opens(path: Path) -> set[tuple[str, str]]:
    """r7 (REVIEW-oi744-r6-fable-r1 MAJOR-2): the ``LEGOPEN<TAB><root><TAB><leg><TAB><cap>`` markers the runline appends BEFORE a
    leg starts -> {(resolved root, leg)}. An open leg with no LEG-OK figure is a leg that died, was killed or breached its cap:
    its spend is unknown unless its directory is still there to be counted live."""
    out: set[tuple[str, str]] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("LEGOPEN\t"):
            parts = line.split("\t")
            if len(parts) != 4 or not parts[3].strip().isdigit():
                raise ValueError(f"registry {path}: malformed LEGOPEN line {line!r}")
            out.add((str(Path(parts[1]).resolve()), parts[2]))
    return out


def measurement_spend(
    roots: Sequence[Path],
    recorded: Mapping[tuple[str, str], int] | None = None,
    opened: Iterable[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """MAJOR-2 (G3SB pilot review): the km-generate calls spent by EVERY leg under EVERY oi744 t3 run root — a re-driven pilot,
    a halted or a voided leg included. A leg dir is any child of a root holding leg-*.json, local-only/ledger or
    local-only/answers.jsonl. Its count = the gateway ledger (local-only/ledger, the cap's own source) when present, else the
    leg-*.json ``km_generate_calls_ledger`` (stub legs carry no ledger dir); a leg that has answers but neither REFUSES
    (ValueError: unknown spend can never be counted as zero). Roots are de-duplicated by resolved path.
    r5 review MINOR-1 (ii)/(iii): ``recorded`` = the registry's LEG-OK figures; each leg counts max(recorded, live), a recorded
    leg whose dir is gone counts its recorded figure, and a registered root that is MISSING refuses when NO figure of it is
    recorded. r7 (r6 review MAJOR-2, the r6 docstring over-claimed "unless every figure it carried is recorded"): ``opened`` =
    the registry's LEGOPEN markers; an OPEN leg with no LEG-OK figure whose directory is gone (its root deleted, or the leg dir
    alone) is UNKNOWN spend -> ValueError. Legs started before the LEGOPEN marker existed (the pilot's L2 / L3) carry no marker:
    for them the old door (no figure of a missing root at all -> refuse) is the only one."""
    rec = dict(recorded or {})
    opn = {(str(Path(r).resolve()), leg) for r, leg in (opened or ())}
    # r8 (REVIEW-oi744-r7-fable-r1 NIT-1): a LEGOPEN marker whose root is not a registered root would be checked by nothing —
    # refuse it instead of reading its spend as 0
    reg_roots = {str(Path(r).resolve()) for r in roots}
    orphans = sorted({f"{r}/{leg}" for r, leg in opn if r not in reg_roots})
    if orphans:
        raise ValueError(
            f"LEGOPEN marker(s) {orphans} name a root that is not a registered run root — spend unknown"
        )

    def unknown(root: str, present: set[tuple[str, str]]) -> list[str]:
        return sorted(
            leg for (r, leg) in opn if r == root and (r, leg) not in rec and (r, leg) not in present
        )

    seen: set[Path] = set()
    legs: list[dict[str, Any]] = []
    done: set[tuple[str, str]] = set()
    dirs: set[tuple[str, str]] = (
        set()
    )  # every leg directory that exists (a crashed-before-any-call leg is the I27 residual)
    for root in roots:
        rr = Path(root).resolve()
        if rr in seen:
            continue
        seen.add(rr)
        if not rr.is_dir():
            if not any(k[0] == str(rr) for k in rec):
                raise ValueError(
                    f"registered run root {rr} is missing and no LEG-OK figure of it is recorded"
                )
            lost = unknown(str(rr), set())
            if lost:
                raise ValueError(
                    f"registered run root {rr} is missing and its OPEN leg(s) {lost} have no LEG-OK figure — spend unknown"
                )
            continue
        for ld in sorted(x for x in rr.iterdir() if x.is_dir()):
            dirs.add((str(rr), ld.name))
            led, js = ld / "local-only" / "ledger", sorted(ld.glob("leg-*.json"))
            if led.is_dir():
                n, src = ledger_km_generate(led), "ledger"
            elif js:
                n, src = (
                    sum(int(json.loads(j.read_text())["km_generate_calls_ledger"]) for j in js),
                    "leg-json",
                )
            elif (ld / "local-only" / "answers.jsonl").exists():
                raise ValueError(
                    f"{ld}: answers exist but no ledger and no leg record — spend unknown"
                )
            else:
                continue
            k = (str(rr), ld.name)
            if k in rec and rec[k] > n:
                n, src = rec[k], f"registry (live {src} {n})"
            done.add(k)
            legs.append({"root": str(rr), "leg": ld.name, "calls": n, "source": src})
    for root in sorted({str(Path(r).resolve()) for r in roots if Path(r).resolve().is_dir()}):
        lost = unknown(root, dirs)
        if lost:
            raise ValueError(
                f"{root}: OPEN leg(s) {lost} have neither a leg directory nor a LEG-OK figure — spend unknown"
            )
    for (root, leg), n in sorted(rec.items()):
        if (root, leg) not in done:
            legs.append({"root": root, "leg": leg, "calls": n, "source": "registry (leg dir gone)"})
            seen.add(Path(root))
    return {"roots": len(seen), "legs": legs, "total": sum(x["calls"] for x in legs)}


def load_jsonl(p: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import jsonl_lines

    return [json.loads(x) for x in jsonl_lines(p.read_text(encoding="utf-8")) if x.strip()]


def local_only(p: str | Path) -> Path:
    p = Path(p)
    if "local-only" not in p.parts:
        raise A.Unpinned(f"{p}: a text-bearing file must sit under local-only/")
    return p


def unit_row(
    qid: str, arm: str, leg: str, oc: Any, rec: S.UnitRecord, wall_ms: float
) -> dict[str, Any]:
    return {
        "qid": qid,
        "arm": arm,
        "leg": leg,
        "seam": A.ARMS[arm].seam,
        "trace_id": str(oc.trace_id),
        "answer_id": str(oc.answer_id),
        "status": oc.status,
        "markdown": oc.markdown,
        "composer_version": oc.composer_version,
        "blocks": [cv_block(b) for b in oc.citations],
        "post_check": {
            "keys": sorted(oc.post_check or {}),
            "tier3": (oc.post_check or {}).get("tier3"),
        },
        "tier1_selected": rec.tier1_selected,
        "tier1_offered": rec.tier1_offered,
        "withheld": rec.withheld,
        "chunk_meta": rec.chunk_meta,
        "raw_text": rec.raw_text,
        "shadow": rec.shadow,
        "irr": rec.irr,
        "mapped": rec.mapped,
        "digest_chunks": rec.digest_chunks,
        "tier3_record": rec.tier3_record,
        "seam_calls": rec.seam_calls,
        "gen_calls": rec.gen_calls,
        "warnings": [w.get("kind") or w.get("class") for w in (oc.warnings or [])],
        "wall_ms": round(wall_ms, 1),
    }


# ------------------------------------------------------------------------------------------------ the job loop


def drive(
    jobs: Sequence[tuple[str, str]],
    *,
    one: Callable[[tuple[str, str]], None],
    k: int,
    cap: int | None,
    count_fn: Callable[[], int],
    say: Callable[[str], None],
) -> dict[str, Any]:
    """Submit ``jobs`` at width ``k``; before EACH submit read ``count_fn()`` (the ledger) + the reservation of every ask in
    flight and stop submitting when the next ask could cross ``cap``. -> {submitted, halted, peak_in_flight, ledger_at_halt}."""
    sem = threading.Semaphore(k)
    lock = threading.Lock()
    st: dict[str, Any] = {
        "now": 0,
        "peak": 0,
        "reserved": 0,
        "submitted": 0,
        "halted": False,
        "ledger_at_halt": None,
    }

    def run(job: tuple[str, str], res: int) -> None:
        try:
            one(job)
        finally:
            with lock:
                st["now"] -= 1
                st["reserved"] -= res
            sem.release()

    with ThreadPoolExecutor(max_workers=k) as ex:
        for job in jobs:
            sem.acquire()
            res = reserve_for(job[1])
            with lock:
                used = count_fn()
                if cap is not None and used + st["reserved"] + res > cap:
                    st["halted"], st["ledger_at_halt"] = True, used
                    sem.release()
                    say(
                        f"HALT call cap {cap}: ledger {used} + reserved {st['reserved']} + next {res}"
                    )
                    break
                st["now"] += 1
                st["peak"] = max(st["peak"], st["now"])
                st["reserved"] += res
                st["submitted"] += 1
                say(f"ask {job[0]} {job[1]} in_flight={st['now']}")
            ex.submit(run, job, res)
    return {k2: st[k2] for k2 in ("submitted", "halted", "peak", "ledger_at_halt")}


def cmd_run(
    a: argparse.Namespace,
) -> int:  # pragma: no cover - live / stub executions are the evidence
    run_root = Path(a.run_root)
    lo = run_root / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    out_path = lo / "answers.jsonl"
    from km.common.config import load_config

    cfg = load_config(toml_path=Path(a.toml))
    toml = cfg.toml
    A.refuse_unpinned(toml)
    arms = a.arms.split(",")
    for arm in arms:
        if arm not in A.ARMS:
            raise A.Unpinned(f"unknown / undriven arm {arm!r} (driven arms {sorted(A.ARMS)})")
    pack = {str(q["qid"]): q for q in load_jsonl(local_only(a.pack))}
    qids = [q for q in a.qids.split(",") if q] if a.qids else sorted(pack)
    unknown = [q for q in qids if q not in pack]
    if unknown:
        raise A.Unpinned(f"{len(unknown)} qid(s) not in the pack")
    bounds = A.bounds()
    if out_path.exists():
        raise A.Unpinned(f"{out_path} exists — a leg is driven ONCE into a fresh run root")
    log = (lo / f"leg-{a.leg}.log").open("a", encoding="utf-8")
    lock = threading.RLock()
    errors: list[dict[str, Any]] = []

    def say(msg: str) -> None:
        with lock:
            log.write(f"{datetime.now(UTC).isoformat()} {msg}\n")
            log.flush()

    restore_bb = None
    if a.stub:
        import km.retrieval.ask as ask_mod
        from tier3read import stub as ST

        world = ST.World(qids, seed=a.stub_seed)
        restore_bb = ask_mod.build_blocks
        ask_mod.build_blocks = world.build_blocks
        llm = ST.StubLLM()
        engine = None
        current_db = "stub"
        k = a.fanout_k or 4
        caps, dmode = {"stub": k}, "stub"
        count_fn: Callable[[], int] = lambda: llm.calls  # noqa: E731
        gen_timeout = (None, "stub (no gateway read)")

        stub_fail = {x for x in (a.stub_fail_qids or "").split(",") if x}

        def ask_fn(q: str, acfg: Any) -> Any:
            if (
                q in stub_fail
            ):  # r8 (REVIEW-oi744-r7-fable-r1 MAJOR-1): a stub-only raised ask -> errors.jsonl, no row
                raise RuntimeError(f"stub-injected ask failure for {q}")
            return world.ask(acfg, llm, q)

        def make_draw(q: str) -> Any:
            return ST.stub_draw(q)

    else:
        if a.stub_fail_qids:
            raise A.Unpinned(
                "--stub-fail-qids is a stub-only fault injection (refused on a live leg)"
            )
        if a.stub_tier1_swap_qids:
            raise A.Unpinned(
                "--stub-tier1-swap-qids is a stub-only fault injection (refused on a live leg)"
            )
        refuse_dsn(os.environ.get("KM_DATABASE_URL", ""))
        import kg_useful as ku
        from oi341_pool_build import eligible_chunk_ids
        from rp_capture import _seeded_config, config_parity
        from sqlalchemy import text
        from surge.driver import read_adjudicate_timer, read_adjudication_enabled

        from km.common.config import cfg_value
        from km.common.db import get_engine
        from km.common.llm import LLMClient
        from km.evalx.adapters_live_claims import _NoCacheLLM
        from km.evalx.adapters_live_retrieval import resolve_fanout_width
        from km.retrieval.ask import run_ask

        engine = get_engine("api")
        with engine.connect() as conn:
            current_db = str(conn.execute(text("SELECT current_database()")).scalar())
            conn.execute(text("SET TRANSACTION READ ONLY"))
            universe = eligible_chunk_ids(conn)
            conn.rollback()
        if current_db != a.expect_db:
            raise A.Unpinned(f"current_database() = {current_db!r}, expected {a.expect_db!r}")
        client = LLMClient()
        gv, sc = client.generate_verbose, client._stream_chat

        def generate_verbose(messages, **kw):
            out = gv(messages, **kw)
            S.record_generation(kw.get("max_tokens", 1024), out[1])
            return out

        def _stream_chat(messages, **kw):
            out = sc(messages, **kw)
            S.record_generation(kw["max_tokens"], out[1])
            return out

        client.generate_verbose = generate_verbose
        client._stream_chat = _stream_chat
        gen_timeout = client.generating_default("km-generate")
        check_gen_timeout(gen_timeout)
        inner = _NoCacheLLM(client)
        llm = ku.OneItemLLM(inner)
        phase = str(
            os.environ.get("KM_SYSTEM_PHASE") or cfg_value(toml, "system.phase", "ingestion")
        )
        ku.refuse_preconditions(
            dsn=os.environ.get("KM_DATABASE_URL", ""),
            expect_db=a.expect_db,
            engine_db=str(engine.url.database),
            current_db=current_db,
            adjudication_enabled=read_adjudication_enabled(cfg),
            timer_state=read_adjudicate_timer(),
            parity_all_equal=bool(
                config_parity(toml, _seeded_config(engine, a.expect_db))["all_equal"]
            ),
            phase=phase,
            universe_n=len(universe),
            expect_universe=len(universe),
            llm_wrapper_name=type(inner).__name__,
        )
        k, caps, dmode = resolve_fanout_width(list(FOUR_ALIASES), dict(toml), a.fanout_k)
        ledger_root = Path(os.environ.get("KM_GATEWAY_LEDGER_DIR") or "")
        if not ledger_root.parts or "local-only" not in ledger_root.parts:
            raise A.Unpinned(
                "KM_GATEWAY_LEDGER_DIR must name this leg's <run root>/local-only/ledger (the cap counts it)"
            )
        count_fn = lambda: ledger_km_generate(ledger_root)  # noqa: E731

        def ask_fn(q: str, acfg: Any) -> Any:
            return run_ask(engine, acfg, llm, query=pack[q]["question"], user_id=USER_ID)

        def make_draw(q: str) -> Any:
            import km.retrieval.keyword_llm as kl
            from km.retrieval.keyword_langs import resolve_keyword_plan
            from km.retrieval.qlang import detect_query_language, normalize_query

            t = A.arm_toml(toml, "OFF")
            text_q = pack[q]["question"]
            return kl.start_keyword_llm(
                llm,
                t,
                normalize_query(text_q),
                detect_query_language(text_q),
                resolve_keyword_plan(t),
            ).collect()

    started = datetime.now(UTC).isoformat()
    say(
        f"start leg={a.leg} db={current_db} k={k} caps={caps} dispatcher={dmode} arms={arms} q={len(qids)} cap={a.call_cap}"
    )
    if a.draws_from:
        draws = {o["qid"]: draw_from_json(o["draw"]) for o in load_jsonl(local_only(a.draws_from))}
        missing = [q for q in qids if q not in draws]
        if missing:
            raise A.Unpinned(f"--draws-from lacks {len(missing)} qid(s)")
        draws_src = "reused"
    else:
        with ThreadPoolExecutor(max_workers=k) as ex:
            draws = dict(zip(qids, ex.map(make_draw, qids), strict=True))
        draws_src = "drawn"
    (lo / "draws.jsonl").write_text(
        "".join(
            json.dumps({"qid": q, "draw": draw_to_json(draws[q])}, sort_keys=True) + "\n"
            for q in qids
        ),
        encoding="utf-8",
    )
    draw_fall_open = sum(1 for q in qids if getattr(draws[q], "failure", None))
    labels_of = {
        q: {c: bool(v.get("relevant")) for c, v in (pack[q].get("labels") or {}).items()}
        for q in qids
    }
    inst = S.install()

    def one(job: tuple[str, str]) -> None:
        qid, arm = job
        t1 = time.perf_counter()
        try:
            acfg = dataclasses.replace(cfg, toml=A.arm_toml(toml, arm))
            prep = S.Prep(qid=qid, draw=draws[qid], labels=labels_of[qid])
            with S.ask_context(A.ARMS[arm].seam, prep, bounds) as rec:
                oc = ask_fn(qid, acfg)
            row = unit_row(qid, arm, a.leg, oc, rec, (time.perf_counter() - t1) * 1000.0)
            if a.stub and arm == "ON" and qid in stub_swap:
                # r9 (lane G3R9): a stub-only tier-1 drift on the ON arm (the R-136-76 NO READING shape: one tier-1 passage
                # swapped) so the stub chain can drive a COMPLETE L4 that reads NO READING by the tier-1 two-sided excess void
                row["tier1_selected"] = [*row["tier1_selected"][:-1], f"stub-swapped-{qid}"]
            with lock, out_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, default=str, sort_keys=True, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001 — recorded per unit; the leg reports it
            import traceback

            err = {
                "qid": qid,
                "arm": arm,
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "where": traceback.format_exc()[-1500:],
            }
            with lock:
                errors.append(err)
                with (lo / "errors.jsonl").open("a", encoding="utf-8") as ef:
                    ef.write(json.dumps(err, sort_keys=True) + "\n")
            say(f"ERROR {qid} {arm} {type(exc).__name__}")

    jobs = question_major(qids, arms)
    stub_swap = {x for x in (a.stub_tier1_swap_qids or "").split(",") if x}
    try:
        st = drive(jobs, one=one, k=k, cap=a.call_cap, count_fn=count_fn, say=say)
    finally:
        S.uninstall(inst)
        if restore_bb is not None:
            import km.retrieval.ask as ask_mod

            ask_mod.build_blocks = restore_bb
    used = count_fn()
    report = {
        "leg": a.leg,
        "mode": "stub" if a.stub else "live",
        "current_database": current_db,
        "started_utc": started,
        "ended_utc": datetime.now(UTC).isoformat(),
        "arms": arms,
        "questions": len(qids),
        "jobs": len(jobs),
        "submitted": st["submitted"],
        "halted": st["halted"],
        "errors": len(errors),
        "fanout": {"k": k, "caps": caps, "dispatcher_mode": dmode, "peak_in_flight": st["peak"]},
        "call_cap": a.call_cap,
        "km_generate_calls_ledger": used,
        "gen_timeout_default_s": gen_timeout[0],
        "gen_timeout_anchored": gen_timeout[1],
        "keyword_draws": draws_src,
        "keyword_draw_fall_opens": draw_fall_open,
        "bounds": bounds,
        "km_toml_sha256": hashlib.sha256(Path(a.toml).read_bytes()).hexdigest(),
        "pack_sha256": hashlib.sha256(Path(a.pack).read_bytes()).hexdigest(),
        "answers_sha256": hashlib.sha256(out_path.read_bytes()).hexdigest()
        if out_path.exists()
        else None,
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "seams_sha256": hashlib.sha256(Path(S.__file__).read_bytes()).hexdigest(),
        "arms_sha256": hashlib.sha256(Path(A.__file__).read_bytes()).hexdigest(),
        "keyword_draw": "FROZEN per question (one production draw) — a stated deviation from production",
    }
    (run_root / f"leg-{a.leg}.json").write_text(
        json.dumps(report, indent=1, sort_keys=True, default=str) + "\n"
    )
    say(
        f"end submitted={st['submitted']}/{len(jobs)} errors={len(errors)} peak_in_flight={st['peak']} ledger={used}"
    )
    log.close()
    print(
        f"T3-LEG {a.leg} mode={report['mode']} submitted={st['submitted']}/{len(jobs)} errors={len(errors)} "
        f"halted={st['halted']} k={k} peak_in_flight={st['peak']} km_generate_calls={used} cap={a.call_cap}"
    )
    if st["halted"]:
        return EXIT_HALTED
    return 0 if not errors else EXIT_UNIT_ERRORS


# ------------------------------------------------------------------------------------------------ pack


def build_pack(
    pool: Sequence[Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
    controls: Sequence[Mapping[str, Any]],
    *,
    pilot_n: int | None,
    seed: str,
    exclude: frozenset[str] = frozenset(),
    origin_of: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Stratum = L1 questions with >= 1 labelled-relevant P1 remainder passage (l1_kit fold's own rule; over SEVERAL L1 roots it
    is l1t_kit's COMBINED rule = the sum of each root's fold stratum, the roots' questions disjoint). ``pilot_n`` -> a seeded
    draw of that many stratum questions (no controls); else every stratum question + the controls. ``origin_of`` (several L1
    roots only, r5 review MAJOR-2): {qid: L1 root origin} -> each stratum row carries ``origin`` and the counts add
    ``stratum_by_origin``; None keeps the single-root rows and counts byte-identical."""
    lab: dict[str, dict[str, dict[str, Any]]] = {}
    for r in labels:
        lab.setdefault(str(r["qid"]), {})[str(r["chunk_id"])] = {
            "relevant": bool(r["relevant"]),
            "p1": bool(r["p1"]),
            "doc_id": str(r["doc_id"]),
        }
    qtext = {str(e["qid"]): (str(e["query"]), str(e.get("language", "en"))) for e in pool}
    stratum = sorted(
        q
        for q, ls in lab.items()
        if any(v["relevant"] and v["p1"] for v in ls.values()) and q not in exclude
    )
    if pilot_n is not None:
        if pilot_n > len(stratum):
            raise A.Unpinned(f"pilot n {pilot_n} > stratum {len(stratum)}")
        chosen = sorted(random.Random(f"{seed}|pilot").sample(stratum, pilot_n))
        ctrl: list[Mapping[str, Any]] = []
    else:
        chosen = stratum
        ctrl = controls
    out: list[dict[str, Any]] = [
        {
            "qid": q,
            "question": qtext[q][0],
            "language": qtext[q][1],
            "role": "stratum",
            "labels": lab[q],
        }
        for q in chosen
    ]
    if origin_of is not None:
        for row in out:
            row["origin"] = origin_of[row["qid"]]
    for c in ctrl:
        out.append(
            {
                "qid": str(c["qid"]),
                "question": str(c["question"]),
                "language": str(c["language"]),
                "role": "control",
                "labels": {},
            }
        )
    counts = {
        "stratum_available": len(stratum),
        "stratum_driven": len(chosen),
        "controls": len(ctrl),
        "labelled_relevant_p1_passages": sum(
            1 for q in chosen for v in lab[q].values() if v["relevant"] and v["p1"]
        ),
        "labelled_irrelevant_passages": sum(
            1 for q in chosen for v in lab[q].values() if not v["relevant"]
        ),
        "questions_with_an_irrelevant_passage": sum(
            1 for q in chosen if any(not v["relevant"] for v in lab[q].values())
        ),
    }
    if origin_of is not None:
        by: dict[str, int] = {}
        for q in stratum:
            by[origin_of[q]] = by.get(origin_of[q], 0) + 1
        counts["stratum_by_origin"] = dict(sorted(by.items()))
    return out, counts


def fold_record(root: Path) -> dict[str, Any]:
    """The L1 root's own fold record (records/L1-fold.txt, the ONE ``L1-FOLD {...}`` line l1_kit / l1t_kit wrote)."""
    p = root / "records" / "L1-fold.txt"
    from km.common.jsonl import jsonl_lines

    lines = [x for x in jsonl_lines(p.read_text(encoding="utf-8")) if x.startswith("L1-FOLD ")]
    if len(lines) != 1:
        raise A.Unpinned(f"{p}: {len(lines)} L1-FOLD lines (expected exactly 1)")
    return json.loads(lines[0][len("L1-FOLD ") :])


def load_l1_roots(
    roots: Sequence[Path],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str] | None, list[dict[str, Any]]]:
    """-> (pool rows, label rows, origin_of | None, per-root record). One root: its files as-is (origin None, the single-root
    pack byte-identical). Several (r5 review MAJOR-2): the question sets must be DISJOINT; every root's labels sha256 and its
    labelled P1 stratum must equal its own records/L1-fold.txt ``labels_sha256`` / ``labelled_p1_stratum`` (the combined stratum
    is then l1t_kit's combined rule by construction); origin = the root's directory name."""
    pool: list[dict[str, Any]] = []
    labels: list[dict[str, Any]] = []
    origin_of: dict[str, str] = {}
    recs: list[dict[str, Any]] = []
    multi = len(roots) > 1
    for root in roots:
        lo = Path(root) / "local-only"
        lp = lo / "l1-labels.jsonl"
        p_rows, l_rows = load_jsonl(lo / "pool-l1.jsonl"), load_jsonl(lp)
        name = Path(root).resolve().name
        lsha = hashlib.sha256(lp.read_bytes()).hexdigest()
        stratum = len({str(r["qid"]) for r in l_rows if bool(r["relevant"]) and bool(r["p1"])})
        rec = {"origin": name, "labels_sha256": lsha, "labelled_p1_stratum": stratum,
               "questions": len(p_rows)}  # fmt: skip
        if multi:
            fr = fold_record(Path(root))
            if fr.get("labels_sha256") != lsha:
                raise A.Unpinned(f"{name}: labels sha256 {lsha} != its L1-FOLD labels_sha256")
            if int(fr.get("labelled_p1_stratum", -1)) != stratum:
                raise A.Unpinned(
                    f"{name}: labelled P1 stratum {stratum} != its L1-FOLD labelled_p1_stratum"
                )
            qs = {str(r["qid"]) for r in p_rows} | {str(r["qid"]) for r in l_rows}
            clash = qs & set(origin_of)
            if clash:
                raise A.Unpinned(f"{name}: {len(clash)} question id(s) also in an earlier L1 root")
            origin_of.update({q: name for q in qs})
        pool += p_rows
        labels += l_rows
        recs.append(rec)
    return pool, labels, (origin_of if multi else None), recs


def cmd_pack(a: argparse.Namespace) -> int:
    pool, labels, origin_of, recs = load_l1_roots([Path(x) for x in a.l1_root])
    controls = load_jsonl(local_only(a.controls)) if a.controls else []
    excl = frozenset(x for x in (a.exclude or "").split(",") if x)
    rows, counts = build_pack(
        pool, labels, controls, pilot_n=a.pilot_n, seed=a.seed, exclude=excl, origin_of=origin_of
    )
    if (
        origin_of is not None
    ):  # MAJOR-2: both labels shas + the per-origin counts in the pack record
        counts["l1_roots"] = recs
        counts["combined_labelled_p1_stratum"] = sum(r["labelled_p1_stratum"] for r in recs)
    out = local_only(a.out)
    if out.exists():
        raise A.Unpinned(f"{out} exists — a pack is written ONCE")
    out.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows).encode()
    out.write_bytes(data)
    (out.parent / (out.stem + ".qids")).write_text("".join(r["qid"] + "\n" for r in rows))
    print(
        "T3-PACK "
        + json.dumps({**counts, "sha256": hashlib.sha256(data).hexdigest()}, sort_keys=True)
    )
    return 0


# ------------------------------------------------------------------------------------------------ grading + readings


def a1_row_adapter(r: Mapping[str, Any]) -> dict[str, Any]:
    """An A1 claimvalue answer row -> the driver row shape the grading view reads (C1 audit on real outputs only): chunk refs
    play their own document, language en; raw text = the block text the composer was shown."""
    blocks = [
        {
            "cite_id": b["cite_id"],
            "kind": b["kind"],
            "ref_id": b["ref_id"],
            "title": b.get("title"),
            "text": b.get("text"),
            "doc_id": None,
        }
        for b in r["cv_blocks"]
    ]
    meta = {
        b["ref_id"]: {"doc_id": b["ref_id"], "language": "en", "title": b.get("title") or ""}
        for b in blocks
        if b["kind"] == "chunk"
    }
    return {
        "qid": r["qid"],
        "arm": r["arm"],
        "markdown": r["markdown"],
        "blocks": blocks,
        "post_check": {"keys": r["post_check"].get("keys", [])},
        "chunk_meta": meta,
        "raw_text": {b["ref_id"]: str(b.get("text") or "") for b in blocks if b["kind"] == "chunk"},
        "digest_chunks": [],
    }


def cmd_c1_audit(a: argparse.Namespace) -> int:
    from tier3read import gradeview as G

    rows = load_jsonl(Path(a.answers))
    if a.a1_arm:
        rows = [a1_row_adapter(r) for r in rows if r["arm"] == a.a1_arm]
        treat_all = True
    else:
        rows = [r for r in rows if r["arm"] == "ON"]
        treat_all = False
    qlang = {str(r["qid"]): "en" for r in rows}
    if a.pack:
        qlang.update({str(q["qid"]): str(q["language"]) for q in load_jsonl(Path(a.pack))})
    res = G.c1_whitespace_audit(rows, qlang, treat_all_chunks=treat_all)
    print(
        f"C1WS-INPUT answers={len(rows)} answers_with_units={res['answers_with_units']} treat_all_chunks={treat_all}"
    )
    ok = True
    for name in G.WS_TRANSFORMS:
        eq, n = res[name]
        ok &= eq == n
        print(f"C1WS-PAIRS transform={name} units equal on {eq}/{n} answers: {eq == n}")
    mv, el = res["RELEVANT-renumber"]
    print(
        f"C1WS-SENS relevant transform (a cited marker renumbered to another block) moves the units on {mv}/{el} answers"
    )
    print(f"C1WS-VERDICT all whitespace-codepoint transforms equal: {ok}")
    # MINOR-2: the sensitivity check binds only where an answer is ELIGIBLE (a digest-cited sentence + a second digest with
    # different text); el == 0 is printed, never a refusal (the whitespace equality is the audit; the sensitivity is shown
    # on real answers in the card, s01 "S01-SENS").
    print(f"C1WS-SENS-ELIGIBLE {el} (sensitivity binds only when > 0)")
    return 0 if ok and (el == 0 or mv == el) else 1


def _pack_map(p: str) -> dict[str, dict[str, Any]]:
    return {str(q["qid"]): q for q in load_jsonl(Path(p))}


def cmd_stage_grade(a: argparse.Namespace) -> int:
    from tier3read import gradeview as G

    rows = load_jsonl(Path(a.answers))
    try:
        counts = G.stage(
            rows,
            _pack_map(a.pack),
            a.views.split(","),
            local_only(a.out_dir),
            Path(a.rubric),
            a.salt,
        )
    except (
        ValueError
    ) as exc:  # NIT-2: a named exit, never a traceback (budget, probes, canaries, rotation)
        print(f"T3-STAGE-REFUSED {type(exc).__name__}: {exc}")
        return EXIT_STAGE_REFUSED
    print("T3-STAGE " + json.dumps(counts, sort_keys=True))
    for p in counts["prompts"]:
        print(f"DISPATCH oi537-grader-opus {p}")
    return 0


def cmd_fold_grades(a: argparse.Namespace) -> int:
    from tier3read import gradeview as G

    out = G.fold(local_only(a.grade_dir))
    dest = local_only(a.out)
    dest.write_text(json.dumps(out, sort_keys=True) + "\n", encoding="utf-8")
    summary = {
        v: {"units": len(out[v]["faith_grades"]), "probe_flagged": out[v]["probe_flagged"]}
        for v in out
        if isinstance(out[v], dict) and "faith_grades" in out[v]
    }
    print(
        "T3-FOLD "
        + json.dumps({"void_shards": out["void_shards"], "views": summary}, sort_keys=True)
    )
    return 0 if not out["void_shards"] else 5


def cmd_pilot(a: argparse.Namespace) -> int:
    from tier3read import pilot as P
    from tier3read import record as R

    rows = load_jsonl(Path(a.answers))
    folded = json.loads(Path(a.fold).read_text())
    g = P.gate_readings(
        rows, _pack_map(a.pack), folded, [v for v in (a.void or "").split(";") if v]
    )
    res = P.separation(g, a.n)
    for arm in ("ON", "ON-IRR", "ON-DROP"):
        d = g.get(arm, {}).get("tier1_drift")
        if d:
            print(
                f"T3-PILOT-DRIFT REPORT-ONLY {arm} treat {d['treat_mismatch']}/{d['n']} control {d['control_mismatch']}/{d['n']} "
                f"excess {d['excess']:+.4f} three-way {d['three_way_mismatch']}/{d['n']}"
            )
    if "tier1_control" in g:
        c = g["tier1_control"]
        print(
            f"T3-PILOT-CONTROL-CHURN {c['control_mismatch']}/{c['n']} (void above {R.RULE.CHURN_MAX})"
        )
    # r5 review MINOR-3 / pilot r2 MINOR-3, REPORT-ONLY (the void above reads the pilot card rev 2's census, unchanged): the
    # OFF / OFF' census from those two arms alone, independent of any treatment arm's completeness.
    oc = P.control_census_off(rows, _pack_map(a.pack))
    print(
        f"T3-PILOT-CONTROL-CENSUS-OFF REPORT-ONLY {oc['control_mismatch']}/{oc['n']} (questions with both OFF and OFF')"
    )
    # pilot r2 NIT-2 / R-132-13: the fall-open COUNT per treatment arm (the record's void_reasons carry the > 5 % void)
    for arm in ("ON", "ON-IRR", "ON-DROP"):
        if any(r["arm"] == arm for r in rows):
            trig, fo = R.fall_open(r for r in rows if r["arm"] == arm)
            print(
                f"T3-PILOT-FALLOPEN {arm} triggered={trig} fall_opens={fo} (void > {R.FALL_OPEN_MAX})"
            )
    Path(a.out).write_text(
        json.dumps({"gates_read": g, "separation": res}, indent=1, sort_keys=True) + "\n"
    )
    for name, v in res["gates"].items():
        print(
            f"T3-PILOT-GATE {name} value={v['value']} bar={v['bar']} known_worse_fails={v['known_worse_fails']}"
        )
    print(f"T3-PILOT-VERDICT {res['verdict']} why={res['why']}")
    if res["verdict"] == "PASS":
        Path(a.estimates).write_text(json.dumps(res["estimates"], sort_keys=True) + "\n")
        print(f"T3-PILOT-ESTIMATES {json.dumps(res['estimates'], sort_keys=True)}")
        return 0
    return 3 if res["verdict"] == "REDESIGN" else 5


def cmd_rerun(a: argparse.Namespace) -> int:
    from tier3read import pilot as P

    pack = _pack_map(a.pack)
    pilot_rows = load_jsonl(Path(a.pilot_answers))
    rerun_on = [r for r in load_jsonl(Path(a.rerun_answers)) if r["arm"] == "ON"]
    base = [r for r in pilot_rows if r["arm"] in ("OFF", "OFF2")]
    gp = P.gate_readings(
        [r for r in pilot_rows if r["arm"] in ("OFF", "OFF2", "ON")],
        pack,
        json.loads(Path(a.pilot_fold).read_text()),
    )
    gr = P.gate_readings(base + rerun_on, pack, json.loads(Path(a.rerun_fold).read_text()))
    res = P.rerun_same(gp, gr)
    print(f"T3-RERUN pilot={res['pilot']} rerun={res['rerun']} readable={res['readable']}")
    print(f"T3-RERUN-SAME-VERDICT {res['same_verdict']}")
    return 0 if res["same_verdict"] else 3


def cmd_spend(a: argparse.Namespace) -> int:
    roots = [Path(x) for x in a.root]
    figs: dict[tuple[str, str], int] = {}
    opens: set[tuple[str, str]] = set()
    try:
        if a.roots_file and Path(a.roots_file).exists():
            reg_roots, figs = read_registry(Path(a.roots_file))
            opens = read_registry_opens(Path(a.roots_file))
            roots += reg_roots
        sp = measurement_spend(roots, figs, opens)
    except ValueError as exc:
        print(f"T3-SPEND-REFUSED {exc}")
        return EXIT_REFUSED
    for x in sp["legs"]:
        print(
            f"T3-SPEND-LEG {x['root']}/{x['leg']} km_generate_calls={x['calls']} source={x['source']}"
        )
    rem = int(a.cap) - sp["total"]
    print(
        f"T3-SPEND roots={sp['roots']} legs={len(sp['legs'])} total_consumed={sp['total']} cap={a.cap} remaining={rem}"
    )
    if (
        a.roots_file
    ):  # r5 review MINOR-1 (i): the record names the registry and every root it summed
        print(
            f"T3-SPEND-REGISTRY {a.roots_file} roots_summed={sorted({x['root'] for x in sp['legs']})}"
        )
    if a.out:
        Path(a.out).write_text(
            json.dumps({**sp, "cap": int(a.cap), "remaining": rem}, indent=1, sort_keys=True) + "\n"
        )
    return 0 if rem > 0 else EXIT_CAP_SPENT


def i19_census(
    rows: Sequence[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    questions: Sequence[Any],
) -> dict[str, dict[str, int]]:
    """r4 I19 / r5 review MAJOR-2 (OI-761), per L1 origin: a stratum question COUNTS only when the drive's OWN OFF trace
    re-confirms it — its OFF shadow plan triggers AND >= 1 of its labelled-relevant P1 passages sits in that plan's mapped set
    (record.build_reading keeps exactly those as rel_passages; the rule's P1 n is their count, so the reading voids at < 50
    confirmed by N_MIN_P1). -> {origin: {stratum, confirmed, dropped_untriggered, dropped_unmapped}}."""
    by_q = {q.qid: q for q in questions}
    off = {str(r["qid"]): r for r in rows if r["arm"] == "OFF"}
    out: dict[str, dict[str, int]] = {}
    for qid in sorted(pack):
        q = pack[qid]
        if q.get("role") != "stratum":
            continue
        c = out.setdefault(
            str(q.get("origin") or "l1"),
            {"stratum": 0, "confirmed": 0, "dropped_untriggered": 0, "dropped_unmapped": 0},
        )
        c["stratum"] += 1
        if qid not in by_q:
            continue  # missing arm rows: a NO READING reason of build_reading, counted there
        if not ((off.get(qid) or {}).get("shadow") or {}).get("triggered"):
            c["dropped_untriggered"] += 1
        elif by_q[qid].recovered("P1") is None:
            c["dropped_unmapped"] += 1
        else:
            c["confirmed"] += 1
    return out


def i19_census_off(
    rows: Sequence[Mapping[str, Any]], pack: Mapping[str, Mapping[str, Any]]
) -> dict[str, dict[str, int]]:
    """r7 (REVIEW-oi744-r6-fable-r1 MAJOR-1 (b)): the SAME I19 census as :func:`i19_census`, read from the OFF rows ALONE — so the
    L4 runline can read the confirmed count after the OFF leg and BEFORE the OFF' / ON spend that depends on it. A stratum
    question is confirmed iff its OFF shadow plan triggers AND >= 1 of its labelled-relevant passages of class P1 sits in that
    plan's mapped set (record.labelled_relevant on the OFF shadow's mapped ids — exactly what build_reading hands the rule, so the
    rule's P1 n equals this count whenever every arm row is present; pinned by test). A stratum question with NO OFF row is
    counted ``missing_off`` (never confirmed)."""
    from tier3read import record as R

    off = {str(r["qid"]): r for r in rows if r["arm"] == "OFF"}
    out: dict[str, dict[str, int]] = {}
    for qid in sorted(pack):
        q = pack[qid]
        if q.get("role") != "stratum":
            continue
        c = out.setdefault(
            str(q.get("origin") or "l1"),
            {
                "stratum": 0,
                "confirmed": 0,
                "dropped_untriggered": 0,
                "dropped_unmapped": 0,
                "missing_off": 0,
            },
        )
        c["stratum"] += 1
        r = off.get(qid)
        if r is None:
            c["missing_off"] += 1
            continue
        sh = r.get("shadow") or {}
        if not sh.get("triggered"):
            c["dropped_untriggered"] += 1
            continue
        rel = R.labelled_relevant(
            q.get("labels") or {}, q["language"], list(sh.get("mapped") or [])
        )
        if "P1" in rel.values():
            c["confirmed"] += 1
        else:
            c["dropped_unmapped"] += 1
    return out


def l4off_incomplete(
    rows: Sequence[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    answers_paths: Sequence[Path],
) -> list[str]:
    """r8 (REVIEW-oi744-r7-fable-r1 MAJOR-1 + MINOR-5): the reasons the OFF leg cannot carry the L4 reading, [] when it can.
    ``record.build_reading`` voids the WHOLE reading on ANY pack question — stratum OR control — without all of OFF / OFF' / ON,
    so the OFF' / ON spend is a certain NO READING unless EVERY pack question has its OFF row. A unit whose ask raised writes
    errors.jsonl and NO row (cmd_run); a killed leg writes no leg record; a halted leg stops short. Checked: (i) an OFF row for
    every pack question, by role; (ii) each answers file's sibling errors.jsonl is absent or empty; (iii) each answers file's leg
    record (the one ``leg-*.json`` beside its local-only/) exists, is not halted, carries 0 errors and submitted == jobs, and its
    answers_sha256 is the file's (the record describes THIS file, not an earlier or a topped-up one)."""
    off = {str(r["qid"]) for r in rows if r.get("arm") == "OFF"}
    why: list[str] = []
    miss: dict[str, int] = {}
    for qid, q in sorted(pack.items()):
        if qid not in off:
            role = "stratum" if q.get("role") == "stratum" else "control"
            miss[role] = miss.get(role, 0) + 1
    for role in sorted(miss):
        why.append(f"{miss[role]} {role} question(s) without an OFF row")
    for p in answers_paths:
        p = Path(p)
        if not p.exists():
            # r9 (REVIEW-oi744-r8-fable-r1 MINOR-1): an OFF leg whose EVERY unit raised writes errors.jsonl and NO answers file;
            # it is incomplete (every pack question already counts as "without an OFF row" above), never a refusal
            why.append(
                f"no answers file {p} (every unit raised, or the leg was killed before its first row)"
            )
        ef = p.parent / "errors.jsonl"
        if ef.exists() and ef.read_text(encoding="utf-8").strip():
            from km.common.jsonl import jsonl_lines

            n = sum(1 for ln in jsonl_lines(ef.read_text(encoding="utf-8")) if ln.strip())
            why.append(f"{n} unit error(s) in {ef}")
        legdir = p.parent.parent if p.parent.name == "local-only" else p.parent
        recs = sorted(legdir.glob("leg-*.json"))
        if len(recs) != 1:
            why.append(
                f"{len(recs)} leg record(s) beside {p} (want exactly 1; none = a killed or still-running leg)"
            )
            continue
        lr = json.loads(recs[0].read_text(encoding="utf-8"))
        if lr.get("halted"):
            why.append(f"{recs[0].name}: the leg HALTED (call cap)")
        if int(lr.get("errors") or 0):
            why.append(f"{recs[0].name}: errors={lr.get('errors')}")
        if lr.get("submitted") != lr.get("jobs"):
            why.append(f"{recs[0].name}: submitted {lr.get('submitted')} != jobs {lr.get('jobs')}")
        if p.exists() and lr.get("answers_sha256") != hashlib.sha256(p.read_bytes()).hexdigest():
            why.append(f"{recs[0].name}: answers_sha256 is not the sha256 of {p}")
    return why


#: r8: the OFF leg cannot carry the reading (a missing OFF row, a unit error, a killed / halted leg) — re-drive in a fresh root
EXIT_L4OFF_INCOMPLETE = 10


def cmd_i19_off(a: argparse.Namespace) -> int:
    """Exit 0 when the OFF leg is COMPLETE (:func:`l4off_incomplete`) and its confirmed count >= ``--n-star`` (the L4 reading may
    spend OFF' / ON); 10 when the leg is incomplete (r8, MAJOR-1: the verdict would read NO READING on the same rows whatever
    the count — re-drive L4OFF in a fresh run root); else 9 (NO READING by n*: back to the owner with the per-origin counts; only
    the OFF leg was spent)."""
    # r9 (r8 review MINOR-1): a missing answers file is read as zero OFF rows; l4off_incomplete names it (rc 10)
    rows = [r for p in a.answers if Path(p).exists() for r in load_jsonl(Path(p))]
    pack = _pack_map(a.pack)
    c = i19_census_off(rows, pack)
    for origin, x in sorted(c.items()):
        print(
            f"T3-I19-OFF origin={origin} stratum={x['stratum']} confirmed={x['confirmed']} dropped_untriggered="
            f"{x['dropped_untriggered']} dropped_unmapped={x['dropped_unmapped']} missing_off={x['missing_off']}"
        )
    conf = sum(x["confirmed"] for x in c.values())
    why = l4off_incomplete(rows, pack, [Path(p) for p in a.answers])
    if why:
        for w in why:
            print(f"T3-I19-OFF-INCOMPLETE {w}")
        print(
            f"T3-I19-OFF-TOTAL confirmed={conf} n_star={a.n_star}: L4OFF incomplete — fresh root (OFF' / ON not driven; "
            f"the verdict would read NO READING on these rows)"
        )
        return EXIT_L4OFF_INCOMPLETE
    ok = conf >= int(a.n_star)
    print(
        f"T3-I19-OFF-TOTAL confirmed={conf} n_star={a.n_star}: "
        + (
            "SPEND-OPEN"
            if ok
            else "NO READING (confirmed < n*) — back to the owner, OFF' / ON not driven"
        )
    )
    return 0 if ok else EXIT_NSTAR


#: r7: the I19-confirmed count below which the L4 reading is not decisive at 0.95 at the PILOT's estimates (v01 "V01-NSTAR")
EXIT_NSTAR = 9


#: the MAIN reading's rule t3-v3c (r6 amendment: two-sided treatment excess + the OFF' noise-loss void). The pilot keeps
#: record.RULE (t3-v3b, r5) — this handle is read by ``verdict`` (L4) only.
_R6_PATH = (
    Path(__file__).resolve().parents[2] / "reports/session-136/lanes/g3r5f/probes/verdict_t3_r6.py"
)
#: r7 amendment (REVIEW-oi744-r6-fable-r1 MAJOR-1): rule t3-v3d = t3-v3c with the P1 floor raised to n* (the smallest confirmed
#: n at which the L4 gate OPENS at the pilot's real estimates, lanes/g3r7/probes/v01_gate_by_n.out "V01-NSTAR")
_R7_PATH = (
    Path(__file__).resolve().parents[2] / "reports/session-136/lanes/g3r7/probes/verdict_t3_r7.py"
)


def rule_l4_r6() -> Any:
    from tier3read import record as R

    return R._load("verdict_t3_r6", _R6_PATH)


def rule_l4() -> Any:
    from tier3read import record as R

    rule_l4_r6()  # verdict_t3_r7 imports verdict_t3_r6 by name: load it (and its own imports) first
    return R._load("verdict_t3_r7", _R7_PATH)


def cmd_verdict(a: argparse.Namespace) -> int:
    from tier3read import record as R

    R6 = rule_l4()
    rows = [
        r for p in a.answers for r in load_jsonl(Path(p))
    ]  # r7: the L4 OFF leg + the OFF' / ON leg
    folded = json.loads(Path(a.fold).read_text())
    view = folded["ON"]
    pack = _pack_map(a.pack)
    reading, dropped = R.build_reading(
        rows,
        "ON",
        pack,
        [tuple(x) for x in view["faith_grades"]],
        int(view["probe_flagged"]),
        [v for v in (a.void or "").split(";") if v]
        + ([f"void grading shards {folded['void_shards']}"] if folded["void_shards"] else []),
        A.CLAIM_TABLE_MODE,
    )
    out = R6.verdict(reading)
    out["dropped_unconfirmed"] = dropped
    i19 = i19_census(rows, pack, reading.questions)
    out["i19_by_origin"] = i19
    d = out["tier1_drift"]
    print(
        f"T3-VERDICT-DRIFT treat {d['treat_mismatch']}/{d['n']} control {d['control_mismatch']}/{d['n']} excess "
        f"{(d['excess'] or 0.0):+.4f} (void |excess| > {R6.EXCESS_MAX}; control void > {R6.CHURN_MAX}) three-way "
        f"{d['three_way_mismatch']}/{d['n']} REPORT-ONLY"
    )
    ln = out["loss_noise"]
    print(
        f"T3-VERDICT-NOISE-LOSS all {ln['mean_all']} over {ln['n_all']} en {ln['mean_en']} over {ln['n_en']} "
        f"(void > {R6.LOSS_NOISE_MAX})"
    )
    for origin, c in sorted(i19.items()):
        print(
            f"T3-VERDICT-I19 origin={origin} stratum={c['stratum']} confirmed={c['confirmed']} "
            f"dropped_untriggered={c['dropped_untriggered']} dropped_unmapped={c['dropped_unmapped']}"
        )
    conf = sum(c["confirmed"] for c in i19.values())
    print(
        f"T3-VERDICT-I19-TOTAL confirmed={conf} floor={R6.N_MIN_P1} n_star={R6.N_STAR} (rule {R6.RULE_ID} voids below n*)"
    )
    fo = R.fall_open(r for r in rows if r["arm"] == "ON")
    print(f"T3-VERDICT-FALLOPEN ON triggered={fo[0]} fall_opens={fo[1]} (void > {R.FALL_OPEN_MAX})")
    Path(a.out).write_text(json.dumps(out, indent=1, sort_keys=True, default=str) + "\n")
    print(
        f"T3-VERDICT rule={out['rule']} verdict={out['verdict']} why={out['why']} dropped_unconfirmed={dropped}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI
    p = argparse.ArgumentParser(prog="tier3read.driver")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--run-root", required=True)
    r.add_argument("--pack", required=True)
    r.add_argument("--toml", required=True)
    r.add_argument("--expect-db", default="")
    r.add_argument("--arms", required=True)
    r.add_argument("--leg", required=True)
    r.add_argument("--qids", default="")
    r.add_argument("--fanout-k", type=int, default=None)
    r.add_argument("--call-cap", type=int, default=None)
    r.add_argument("--draws-from", default="")
    r.add_argument("--stub", action="store_true")
    r.add_argument("--stub-seed", default="g3sb-stub")
    r.add_argument(
        "--stub-fail-qids", default=""
    )  # r8: stub-only raised asks (the MAJOR-1 known-worse)
    r.add_argument(
        "--stub-tier1-swap-qids", default=""
    )  # r9: stub-only ON-arm tier-1 drift (a complete L4 reading NO READING by the drift void)
    pk = sub.add_parser("pack")
    pk.add_argument(
        "--l1-root", action="append", required=True
    )  # repeatable (r5 review MAJOR-2: L4 reads BOTH L1 roots)
    pk.add_argument("--controls", default="")
    pk.add_argument("--pilot-n", type=int, default=None)
    pk.add_argument("--seed", default="oi744-pilot-v1")
    pk.add_argument("--exclude", default="")
    pk.add_argument("--out", required=True)
    c = sub.add_parser("c1-audit")
    c.add_argument("--answers", required=True)
    c.add_argument("--a1-arm", default="")
    c.add_argument("--pack", default="")
    sg = sub.add_parser("stage-grade")
    sg.add_argument("--answers", required=True)
    sg.add_argument("--pack", required=True)
    sg.add_argument("--views", required=True)
    sg.add_argument("--out-dir", required=True)
    sg.add_argument("--rubric", required=True)
    sg.add_argument("--salt", required=True)
    fg = sub.add_parser("fold-grades")
    fg.add_argument("--grade-dir", required=True)
    fg.add_argument("--out", required=True)
    pl = sub.add_parser("pilot")
    pl.add_argument("--answers", required=True)
    pl.add_argument("--pack", required=True)
    pl.add_argument("--fold", required=True)
    pl.add_argument("--n", type=int, required=True)
    pl.add_argument("--void", default="")
    pl.add_argument("--out", required=True)
    pl.add_argument("--estimates", required=True)
    rr = sub.add_parser("rerun")
    rr.add_argument("--pack", required=True)
    rr.add_argument("--pilot-answers", required=True)
    rr.add_argument("--rerun-answers", required=True)
    rr.add_argument("--pilot-fold", required=True)
    rr.add_argument("--rerun-fold", required=True)
    sp = sub.add_parser("spend")
    sp.add_argument("--root", action="append", default=[])
    sp.add_argument("--roots-file", default="")
    sp.add_argument("--cap", type=int, required=True)
    sp.add_argument("--out", default="")
    io = sub.add_parser("i19-off")
    io.add_argument("--answers", action="append", required=True)
    io.add_argument("--pack", required=True)
    io.add_argument("--n-star", type=int, required=True)
    vd = sub.add_parser("verdict")
    vd.add_argument("--answers", action="append", required=True)
    vd.add_argument("--pack", required=True)
    vd.add_argument("--fold", required=True)
    vd.add_argument("--void", default="")
    vd.add_argument("--out", required=True)
    a = p.parse_args(argv)
    fn = {
        "run": cmd_run,
        "pack": cmd_pack,
        "c1-audit": cmd_c1_audit,
        "stage-grade": cmd_stage_grade,
        "fold-grades": cmd_fold_grades,
        "pilot": cmd_pilot,
        "rerun": cmd_rerun,
        "verdict": cmd_verdict,
        "spend": cmd_spend,
        "i19-off": cmd_i19_off,
    }[a.cmd]
    try:
        return fn(a)
    except A.Unpinned as exc:
        print(f"tier3read.driver: REFUSED: {exc}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
