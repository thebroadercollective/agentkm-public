"""THE ARM-T ZERO-COST REPLAY (TASKPLAN-XB2 r2 XB2-A; DESIGN-XPROMPT 10.9 B2; RV-XB1 (b)): arm T of the prompt test
must send TODAY's requests. Every XC2-DS-1 passage (Leg S) and, given Leg R's frozen manifest, every Leg R document
runs through production's prepare half on a RECORDING STUB in TWO trees; the sha256 of every request body (messages,
model, budget, temperature, the whole extra body with its guided schema; JSON key order kept) is collected, and the
two request MULTISETS must be EQUAL. No model call: the stub answers as a pure function of the request
(``unit_extract_replay.RecordingStub``, reused), so equal requests give equal answers and the two trajectories stay
together exactly as long as the requests do.

THE TWO SIDES (each its own process, so each imports its own ``km``):

* Leg S, MAIN: the main checkout's ``src`` AND its ``eval/tools`` (its own ``xc2.run``, no arm) at the head of that
  hour; LANE: this lane's ``src`` and ``eval/tools``, ``xc2.run`` in PROMPT-ARM mode with ``--arm T`` (the arm file
  checked under the deployed km.toml first). Both through ``xc2.run.execute`` with stub seams (no identity read, no
  dispatcher, no database).
* Leg R, MAIN: the main checkout's ``src`` with this lane's ``eval/tools`` (the main tree has no Leg R tool); LANE:
  this lane's tree with arm T's variant keyword from the checked arm file (none). BOTH sides are fed the FROZEN
  documents (``legr_dataset.load(...).extract_doc / canon``: the chunks, the known-attribute list and its meta, the
  known-concepts block, the canonical text, exactly what ``legr_run`` hands ``prepare_extract``), so the verdict is
  CODE-PATH equality, main src against lane src (controller D-1386, the fold of RV-XB2RV1 M1: the store's
  known-attribute list carries live claim counts, so a store read moves with every ingestion write and would read
  DIFFERENT with no code defect). Both call ``prepare_extract`` directly on each document (legr_run's call). The
  frozen bytes' fidelity to production's reader is the freeze's own round-trip door; the main side ALSO reads every
  document from the store (read-only, one snapshot: XB2-B's ``legr_draw.DbStore``) and prints a REPORT-ONLY
  per-document STORE-DRIFT line (documents whose reader output or canonical text moved since the freeze, by field);
  it carries no act and never changes the verdict (an unreadable store reads "unread"). Both Leg R sides run with
  ``KM_TOML`` = the deployed km.toml, as legr_run does (RV-XB2RV1 m3: default-path readers on the extract path).

Both sides use the deployed km.toml (``--deployed-toml``) with the claim-capture sink off (a file sink: no request
byte depends on it) and a stated width for the STUB only (no engine is reached).

    # the replay of record (X2; also at launch, L4): prints one EQUAL / DIFFERENT line a leg, writes replay.json
    PYTHONPATH=$PWD/src:$PWD/eval/tools .venv/bin/python -m xprompt.replay_t run \\
        --main /home/user/source/agentkm --deployed-toml /home/user/source/agentkm/km.toml \\
        --arm-file eval/tools/xprompt/arms/xp1-arms.json --out <run root>/local-only/replay \\
        [--manifest <xb2>/legr/local-only/LEGR-MANIFEST.json]
    # one side (what ``run`` spawns; PYTHONPATH chooses the tree):
    python eval/tools/xprompt/replay_t.py side --leg S|R --deployed-toml T --out D [--arm-file F --arm T]
        [--manifest M [--store-drift]] [--limit N]
    python -m xprompt.replay_t compare A.json B.json

Exit: 0 EQUAL, 1 DIFFERENT, 2 refused (a side could not run). Output: counts, heads and hashes only (the run
directories a Leg S side writes hold passage text and stay under the given ``--out``, which must be a local-only
directory).
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
LANE = HERE.parents[3]
SCHEMA = "xp-replay-t/1"
#: the env that moves the extraction path or names a database (never passed to a side)
DROPPED_ENV = ("KM_TOML", "KM_EXTRACT_ENDPOINT", "KM_WORKER_INSTANCE", "KM_SYSTEM_PHASE")
#: the STUB's width (no engine is reached; the fan-out only interleaves the stub's answers)
STUB_WIDTH = 8


class ReplayRefused(Exception):
    """A side could not run (exit 2)."""


def sha_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def git_head(tree: Path) -> str | None:
    p = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    return p.stdout.strip() or None if p.returncode == 0 else None


def git_dirty(tree: Path) -> bool | None:
    p = subprocess.run(
        ["git", "-C", str(tree), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
        check=False,
    )
    return bool(p.stdout.strip()) if p.returncode == 0 else None


def _schema_of(blob: str) -> str:
    rf = (json.loads(blob).get("extra_body") or {}).get("response_format")
    js = rf.get("json_schema") if isinstance(rf, Mapping) else None
    return str(js.get("name")) if isinstance(js, Mapping) else "none"


def summarise(requests: Sequence[str], **extra: Any) -> dict[str, Any]:
    """Text-free: the sorted request sha256 multiset and the per-schema counts."""
    import km

    shas = sorted(sha_text(b) for b in requests)
    src = Path(km.__file__).resolve().parents[1]
    return {
        "schema": SCHEMA,
        "km_src": str(src),
        "tree_head": git_head(src),
        "tree_dirty": git_dirty(src),
        "n_requests": len(shas),
        "by_schema": dict(sorted(Counter(_schema_of(b) for b in requests).items())),
        "requests_sha256": shas,
        "multiset_sha256": sha_text("\n".join(shas)),
        **extra,
    }


def _stub_arrangement(out: Path, alias: str) -> Path:
    p = out / "stub-arrangement.json"
    p.write_text(
        json.dumps(
            {
                "schema": "serve-arrangement-v1",
                "updated_at": "2026-12-07T00:00:00Z",
                "engines": {
                    alias: {
                        "max_num_seqs": STUB_WIDTH,
                        "stated_at": "2026-12-07T00:00:00Z",
                        "source": "xprompt.replay_t stub (no engine is reached)",
                        "written_by": "xprompt.replay_t",
                        "reason": "zero-cost replay on a recording stub",
                        "identity": None,
                        "identity_unread": "a stub",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return p


def _deployed(deployed_toml: Path) -> dict[str, Any]:
    return tomllib.loads(Path(deployed_toml).read_text(encoding="utf-8"))


def side_leg_s(
    out: Path,
    deployed_toml: Path,
    arm_file: Path | None,
    arm: str | None,
    limit: int | None,
) -> dict[str, Any]:
    """One tree's Leg S: ``xc2.run.execute`` over XC2-DS-1 (one rep) on the recording stub."""
    from unit_extract_replay import RecordingStub
    from xc2 import run as xr

    doc = _deployed(deployed_toml)
    alias = str(doc["extraction"]["endpoint"])
    window = int(doc["extraction"]["context_window_tokens"])
    out.mkdir(parents=True, exist_ok=True)
    kw: dict[str, Any] = {}
    if arm_file is not None:
        kw = {"arm_file": arm_file, "arm": arm}
    plan = xr.make_plan(
        alias=alias,
        label=f"replay-{'arm-' + str(arm) if arm else 'today'}",
        reps=1,
        capture_dir="/replay",
        deployed_toml=deployed_toml,
        arrangement_file=_stub_arrangement(out, alias),
        **kw,
    )
    if limit is not None:
        plan.dataset = dataclasses.replace(
            plan.dataset, passages=tuple(plan.dataset.passages[:limit])
        )
    stub = RecordingStub()
    fields = {f.name for f in dataclasses.fields(xr.Seams)}
    seams_kw: dict[str, Any] = {
        "env_file": Path("/nonexistent/xprompt-replay"),
        "require_dispatch": False,
        "require_engine": False,
        "identity_reader": lambda a: {"root": "replay-stub", "max_model_len": window, "alias": a},
        "client_factory": lambda _cfg: stub,
        "require_clean_tree": False,
    }
    if "adapter" in fields:
        seams_kw["adapter"] = "stub"
    code, run_dir = xr.execute(plan, out, xr.Seams(**seams_kw))
    rj = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    return summarise(
        stub.requests,
        leg="S",
        arm=arm,
        units=plan.units,
        run_code=code,
        void=rj.get("void"),
        void_reasons=rj.get("void_reasons")[:5] if rj.get("void_reasons") else [],
        deployed_toml_sha256=hashlib.sha256(Path(deployed_toml).read_bytes()).hexdigest(),
    )


def _cfg(deployed_toml: Path, env_file: Path | None) -> Any:
    import copy

    from km.common.config import DEFAULT_ENV_FILE, load_config

    cfg = load_config(env_file=env_file or DEFAULT_ENV_FILE, toml_path=deployed_toml)
    toml = copy.deepcopy(cfg.toml)
    toml["extraction"]["claim_capture"] = False  # a file sink only: no request byte depends on it
    return dataclasses.replace(cfg, toml=toml)


def _doc_ids(manifest: Path) -> list[str]:
    m = json.loads(Path(manifest).read_text(encoding="utf-8"))
    return [str(e["doc_id"]) for e in m.get("documents") or []]


def compare_drift(
    frozen: Sequence[tuple[str, Mapping[str, Any], str]],
    loaded: Sequence[tuple[Mapping[str, Any] | None, str | None]],
) -> dict[str, Any]:
    """REPORT-ONLY: per document (label, frozen ``doc_to_json``, frozen canon sha256) against the store's (reader
    output as ``doc_to_json`` or None, canon sha256 or None): the documents whose reader output or canonical text
    moved since the freeze, counted by top-level field. Text-free (labels, field names, counts)."""
    fields: Counter[str] = Counter()
    moved: list[str] = []
    unloadable: list[str] = []
    canon_moved = 0
    for (label, fdoc, fcanon), (sdoc, scanon) in zip(frozen, loaded, strict=True):
        if sdoc is None:
            unloadable.append(label)
            continue
        diff = sorted(k for k in set(fdoc) | set(sdoc) if fdoc.get(k) != sdoc.get(k))
        if scanon != fcanon:
            diff.append("canon_text")
            canon_moved += 1
        if diff:
            moved.append(label)
            fields.update(diff)
    return {
        "report_only": "no act: the Leg R verdict is code-path equality on the frozen documents (D-1386)",
        "documents": len(frozen),
        "moved": len(moved),
        "unloadable": len(unloadable),
        "canon_moved": canon_moved,
        "fields_moved": dict(sorted(fields.items())),
        "moved_labels": sorted(moved),
        "unloadable_labels": sorted(unloadable),
    }


def store_drift(manifest: Path, deployed_toml: Path) -> dict[str, Any]:
    """REPORT-ONLY store drift of the frozen documents (MAIN side): every document read from the STORE by
    production's reader in ONE read-only snapshot (XB2-B's ``legr_draw.DbStore``: REPEATABLE READ READ ONLY,
    statement_timeout, current_database = km) and compared with its frozen file. Never raises: an unreadable store
    reads ``unread`` (the drift line is information, never a door)."""
    try:
        from xprompt import legr_dataset
        from xprompt.legr_draw import DbStore

        legr = legr_dataset.load(manifest)
        ids = _doc_ids(manifest)
        frozen = [
            (
                legr.label(d),
                legr_dataset.doc_to_json(legr.extract_doc(d)),
                sha_text(legr.canon(d)),
            )
            for d in ids
        ]
        loaded: list[tuple[Mapping[str, Any] | None, str | None]] = []
        with DbStore(_cfg(deployed_toml, None)).snapshot() as s:
            for d in ids:
                got = s.load(d)
                loaded.append(
                    (
                        legr_dataset.doc_to_json(got.doc) if got.doc is not None else None,
                        sha_text(got.canon_text) if got.canon_text is not None else None,
                    )
                )
        return compare_drift(frozen, loaded)
    except Exception as exc:  # noqa: BLE001 - report-only: a failed read is printed, never a refusal
        return {"report_only": "no act", "unread": type(exc).__name__}


def load_docs_frozen(manifest: Path) -> list[tuple[str, Any, str]]:
    """LANE side of Leg R: every document from the frozen manifest (XB2-B's door)."""
    from xprompt import legr_dataset

    legr = legr_dataset.load(manifest)
    return [(d, legr.extract_doc(d), legr.canon(d)) for d in _doc_ids(manifest)]


def side_leg_r(
    deployed_toml: Path,
    docs: Sequence[tuple[str, Any, str]],
    variant: str | None,
) -> dict[str, Any]:
    """One tree's Leg R: ``prepare_extract`` on every document (arm T's keyword: none) on the recording stub."""
    from unit_extract_replay import RecordingStub

    from km.claims.extract import prepare_extract
    from km.orchestrator.core import Job, StageContext

    cfg = _cfg(deployed_toml, Path("/nonexistent/xprompt-replay"))
    cfg = dataclasses.replace(cfg, database_url=None)
    stub = RecordingStub()
    raised: list[str] = []
    for doc_id, doc, canon in docs:
        ctx = StageContext(
            config=cfg,
            llm=stub,
            derived_dir=Path("/nonexistent"),
            raw_dir=Path("/nonexistent"),
            heartbeat=lambda: None,
        )
        job = Job(job_id=0, stage="extract", doc_id=doc.doc_id, payload={}, attempts=1, priority=5)
        kw = {"prompt_variant": variant} if variant is not None else {}
        try:
            prepare_extract(doc, canon, ctx, job, **kw)
        except Exception as exc:  # noqa: BLE001 - a raise is a count, both sides must raise alike
            raised.append(f"{doc_id[:8]}:{type(exc).__name__}")
    return summarise(
        stub.requests,
        leg="R",
        documents=len(docs),
        raised=sorted(raised),
        deployed_toml_sha256=hashlib.sha256(Path(deployed_toml).read_bytes()).hexdigest(),
    )


def compare(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    ca, cb = Counter(a["requests_sha256"]), Counter(b["requests_sha256"])
    only_a, only_b = sum((ca - cb).values()), sum((cb - ca).values())
    equal = ca == cb and a.get("raised", []) == b.get("raised", [])
    return {
        "verdict": "EQUAL" if equal else "DIFFERENT",
        "n_a": a["n_requests"],
        "n_b": b["n_requests"],
        "only_in_a": only_a,
        "only_in_b": only_b,
        "by_schema_a": a["by_schema"],
        "by_schema_b": b["by_schema"],
        "raised_equal": a.get("raised", []) == b.get("raised", []),
    }


def _arm_variant(arm_file: Path | None, arm: str | None, deployed_toml: Path) -> str | None:
    """Arm T's variant keyword from the CHECKED arm file (the lane side; None on the main side). Arm T names the base
    ("r5a", ADOPT-XP2A D1): under a variant lever the two sides then differ, as they should."""
    if arm_file is None:
        return None
    from xprompt import arms as xarms

    arms = xarms.load(arm_file)
    problems = arms.check(deployed_toml)
    if problems:
        raise ReplayRefused(
            "the arm file does not hold under the deployed km.toml: " + "; ".join(problems)
        )
    from km.claims.unit_extract import BASE_PROMPT

    return arms.arm(str(arm)).prompt_variant or BASE_PROMPT


def cmd_side(a: argparse.Namespace) -> int:
    out = Path(a.out).resolve()
    if "local-only" not in out.parts:
        raise ReplayRefused(
            f"{out}: a side's run directory holds text; give a local-only directory (LANE.09)"
        )
    out.mkdir(parents=True, exist_ok=True)
    deployed = Path(a.deployed_toml).resolve()
    arm_file = Path(a.arm_file).resolve() if a.arm_file else None
    if a.leg == "S":
        res = side_leg_s(out, deployed, arm_file, a.arm, a.limit)
    else:
        if a.manifest is None:
            raise ReplayRefused("--leg R needs --manifest")
        variant = _arm_variant(arm_file, a.arm, deployed)
        # D-1386: BOTH sides are fed the frozen documents; the store is read only for the report-only drift line
        docs = load_docs_frozen(Path(a.manifest))
        if a.limit is not None:
            docs = docs[: a.limit]
        res = side_leg_r(deployed, docs, variant)
        res["arm"] = a.arm
        res["docs_from"] = "frozen manifest"
        if a.store_drift:
            res["store_drift"] = store_drift(Path(a.manifest), deployed)
    path = out / "side.json"
    path.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"XPREPLAY SIDE leg={a.leg} arm={a.arm} n_requests={res['n_requests']} km_src={res['km_src']} out={path}"
    )
    return 0


def _side_env(
    pythonpath: Sequence[Path], drop_db: bool, km_toml: str | None = None
) -> dict[str, str]:
    """A side's env: the path-moving env dropped; ``km_toml`` (Leg R: the deployed km.toml, as legr_run sets it, so
    every default-path reader of the extract path reads the deployed file in BOTH trees; RV-XB2RV1 m3) set back."""
    env = {k: v for k, v in os.environ.items() if k not in DROPPED_ENV}
    if drop_db:
        env.pop("KM_DATABASE_URL", None)
    if km_toml is not None:
        env["KM_TOML"] = km_toml
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in pythonpath)
    return env


def _spawn(args: list[str], env: Mapping[str, str]) -> None:
    p = subprocess.run(
        [sys.executable, str(HERE), *args],
        env=dict(env),
        capture_output=True,
        text=True,
        check=False,
    )
    tail = (p.stdout.strip().splitlines() or [""])[-1]
    if p.returncode != 0:
        err = (p.stderr.strip().splitlines() or [""])[-1]
        raise ReplayRefused(f"side {args[:3]} exited {p.returncode}: {err[:300]}")
    print(tail)


def cmd_run(a: argparse.Namespace) -> int:
    main_tree = Path(a.main).resolve()
    out = Path(a.out).resolve()
    if "local-only" not in out.parts:
        raise ReplayRefused(f"{out}: give a local-only directory (LANE.09)")
    if out.exists():
        raise ReplayRefused(f"{out} exists: a replay directory is never overwritten")
    deployed = str(Path(a.deployed_toml).resolve())
    arm_file = str(Path(a.arm_file).resolve())
    limit = ["--limit", str(a.limit)] if a.limit is not None else []
    legs: dict[str, Any] = {}
    plan = [
        (
            "S",
            [main_tree / "src", main_tree / "eval" / "tools"],
            [LANE / "src", LANE / "eval" / "tools"],
        )
    ]
    if a.manifest:
        plan.append(
            (
                "R",
                [main_tree / "src", LANE / "eval" / "tools"],
                [LANE / "src", LANE / "eval" / "tools"],
            )
        )
    for leg, main_path, lane_path in plan:
        m_out, l_out = out / f"main-{leg}", out / f"lane-{leg}"
        common = ["side", "--leg", leg, "--deployed-toml", deployed, *limit]
        m_extra = (
            ["--manifest", str(Path(a.manifest).resolve()), "--store-drift"] if leg == "R" else []
        )
        l_extra = ["--manifest", str(Path(a.manifest).resolve())] if leg == "R" else []
        toml_env = deployed if leg == "R" else None
        # the MAIN Leg R side keeps the DSN for the report-only store-drift read; no verdict input comes from it
        _spawn(
            [*common, "--out", str(m_out), *m_extra],
            _side_env(main_path, drop_db=leg == "S", km_toml=toml_env),
        )
        _spawn(
            [*common, "--out", str(l_out), "--arm-file", arm_file, "--arm", "T", *l_extra],
            _side_env(lane_path, drop_db=True, km_toml=toml_env),
        )
        ma = json.loads((m_out / "side.json").read_text(encoding="utf-8"))
        la = json.loads((l_out / "side.json").read_text(encoding="utf-8"))
        cmp_ = compare(ma, la)
        legs[leg] = {
            **cmp_,
            "main": {
                k: ma.get(k)
                for k in ("km_src", "tree_head", "tree_dirty", "multiset_sha256", "n_requests")
            },
            "lane": {
                k: la.get(k)
                for k in ("km_src", "tree_head", "tree_dirty", "multiset_sha256", "n_requests")
            },
        }
        print(
            f"XPREPLAY LEG-{leg} {cmp_['verdict']} requests main={cmp_['n_a']} lane={cmp_['n_b']} "
            f"only_main={cmp_['only_in_a']} only_lane={cmp_['only_in_b']} main_head={str(ma.get('tree_head'))[:12]} "
            f"lane_head={str(la.get('tree_head'))[:12]} limit={a.limit}"
        )
        if leg == "R":
            drift = ma.get("store_drift") or {"unread": "not run"}
            legs[leg]["store_drift"] = drift
            print(
                "XPREPLAY LEG-R STORE-DRIFT (report only, no act) "
                + (
                    f"unread={drift['unread']}"
                    if "unread" in drift
                    else f"moved={drift['moved']} of {drift['documents']} unloadable={drift['unloadable']} "
                    f"canon_moved={drift['canon_moved']} fields={json.dumps(drift['fields_moved'], sort_keys=True)}"
                )
            )
    verdict = "EQUAL" if all(v["verdict"] == "EQUAL" for v in legs.values()) else "DIFFERENT"
    rec = {
        "schema": SCHEMA,
        "verdict": verdict,
        "legs": legs,
        "limit": a.limit,
        "arm_file": arm_file,
    }
    (out / "replay.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"XPREPLAY {verdict} legs={sorted(legs)} out={out / 'replay.json'}")
    return 0 if verdict == "EQUAL" else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m xprompt.replay_t")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("side")
    s.add_argument("--leg", choices=("S", "R"), required=True)
    s.add_argument("--deployed-toml", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--arm-file", default=None)
    s.add_argument("--arm", choices=("T",), default=None)
    s.add_argument("--manifest", default=None)
    s.add_argument(
        "--store-drift",
        action="store_true",
        help="Leg R, MAIN side: also read every frozen document from the store (read-only) for the REPORT-ONLY "
        "drift line; never a verdict input (D-1386)",
    )
    s.add_argument(
        "--limit",
        type=int,
        default=None,
        help="the first N passages / documents only (a check, not X2)",
    )
    r = sub.add_parser("run")
    r.add_argument("--main", required=True)
    r.add_argument("--deployed-toml", required=True)
    r.add_argument("--arm-file", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--manifest", default=None)
    r.add_argument("--limit", type=int, default=None)
    c = sub.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "side":
            if (a.arm_file is None) != (a.arm is None):
                raise ReplayRefused("--arm-file and --arm go together")
            return cmd_side(a)
        if a.cmd == "run":
            return cmd_run(a)
        res = compare(
            json.loads(Path(a.a).read_text(encoding="utf-8")),
            json.loads(Path(a.b).read_text(encoding="utf-8")),
        )
        print(f"XPREPLAY {res['verdict']} {json.dumps(res, sort_keys=True)}")
        return 0 if res["verdict"] == "EQUAL" else 1
    except ReplayRefused as exc:
        print(f"XPREPLAY REFUSED {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # run as a FILE by ``run`` in another tree: this file's own directory must not shadow that tree's modules
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE.parent]
    sys.exit(main())
