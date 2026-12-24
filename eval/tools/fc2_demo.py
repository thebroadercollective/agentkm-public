#!/usr/bin/env python3
"""FC-2 demonstration driver (OI-497, R-110-18, W9-B T6; PREREG ``eval/packs/fc2/PREREG-fc2.md``).

Runs the PRODUCTION figure stage — ``km.ingest.figure_stage.prepare_figures(sha, ctx,
force=True)`` — over the FROZEN 85-figure sample of lane FC (session 110), once per run, under
the v1 figure prompt (the known-worse arm) and the v2 figure prompt (the page-language target).
Nothing of the stage is re-implemented: target resolution, prompt rendering, the km-ocr call,
the parse and the whole guard chain are the stage's own. Per run the driver builds a THROWAWAY
derived dir (every frozen PageText page of each sample document, each page's ``figures`` cut to
the SAMPLED figures with their stored ``figure_text`` removed, plus the frozen images copied in
by sha) and a DEEP COPY of km.toml whose only changes are ``[ocr].figure_prompt_path`` and
``[ocr].figure_cut_retry`` pinned false (R-126-7: the instrument measures the FIRST call). km.toml is
never written; no service is touched; no DB engine may be requested (``get_engine`` is replaced
by a raiser for the process).

VOID rules (PREREG §VOID; any one VOIDs the WHOLE demonstration and stops it):
  * the frozen tree does not hash to the pinned manifest sha;
  * a prompt file does not hash to its pinned sha;
  * a run's calls != the sample size;
  * a run's ``prompt_targets`` are not the arm's expected set (v1: EMPTY — v1 carries no target
    slot; v2: EQUAL, row for row, to the pinned map ``eval/packs/fc2/pinned-targets.json``);
  * the fence-count invariant fails (an accepted figure carries exactly one ``figure-text`` block
    after the run, every other figure none);
  * the km-ocr ENGINE-REPORTED identity at a run's start or end differs from the pinned one on any
    field ``km.common.serving.compare_serve_identity`` compares
    (``SERVE_IDENTITY_COMPARED_FIELDS``) — OR on ``engine``, which that function does NOT compare
    and this driver compares EXPLICITLY (a relocation with the same weights/build/KV dtype is a
    re-serve: Fable r1 MAJOR-1) — or any compared field is unreadable;
  * a transport / admission failure escapes ``prepare_figures`` (the stage raises on those).

Fan-out (OI-390): documents run on a thread pool of width ``k`` = ``resolve_fanout_width
(["km-ocr"], toml)`` (the dispatcher's per-engine cap); within a document the stage's own
``run_fanout`` runs at ``CAPTION_FANOUT_K``; every call self-admits through ``/acquire`` (the
real ``LLMClient`` with ``KM_DISPATCH_URL``). The run log records ``k``, the max in-flight count
and the dispatcher mode. The lid.176 singleton is loaded on the main thread first and every
target resolution is SERIALISED under one lock (``_LockedResolver``) — fastText's thread safety
is not relied upon.

Outputs: ``<run-root>/local-only/`` (per-figure rows incl. the description — corpus-derived
text, gitignored) and ``<run-root>/run_log.json`` (operational facts only: calls, in-flight,
identities, VOID reasons, the local-only shas — NO reading; the readings are the scorer's,
``eval/tools/fc2_score.py``).

Usage (a live run is launched detached and stopped ONLY by the pid it wrote itself):
  setsid nohup python eval/tools/fc2_demo.py --run-root DIR --llm live --pidfile DIR.pid \
      > DIR.out 2>&1 &          # then read DIR.pid; poll it in the foreground (<= 9-min loops)
  python eval/tools/fc2_demo.py --run-root DIR --llm live  --rehearse   # synthetic, 1 call/arm
  python eval/tools/fc2_demo.py --run-root DIR --llm stub  [...]        # dry run, no plane
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[2]
DEFAULT_FROZEN = Path("/home/user/source/agentkm/eval/reports/session-110/lanes/fc")
PACK = REPO / "eval/packs/fc2"
PINS = PACK / "pins.json"
PINNED_TARGETS = PACK / "pinned-targets.json"
ARMS = {"v1": "prompts/ocr/figure-v1.md", "v2": "prompts/ocr/figure-v2.md"}
DEFAULT_RUNS = ("v1a", "v2a", "v1b", "v2b")
ALIAS = "km-ocr"
PURPOSE = "fc2-demo"
#: A Cyrillic-capable font for the synthetic rehearsal figure (PIL's default font has no Cyrillic).
SYNTH_FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


class Void(RuntimeError):
    """A PREREG VOID condition: the whole demonstration is void and stops."""


# ------------------------------------------------------------------------------ frozen inputs
def sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_sample(frozen: Path) -> list[dict]:
    return json.loads((frozen / "probes/out/p06_demo_sample.json").read_text())["sample"]


def frozen_manifest_sha(frozen: Path) -> str:
    """The pinned sha over the frozen tree — identical to lane FC2 probe p01's computation."""
    local = frozen / "local-only"
    by_file = json.loads((frozen / "probes/out/p06b_demo_pagetext.json").read_text())[
        "sha256_by_file"
    ]
    h = hashlib.sha256()
    for f in sorted((local / "demo-images").glob("*.png")):
        h.update(f"{f.name} {sha_file(f)}\n".encode())
    for rel in sorted(by_file):
        actual = sha_file(local / "demo-pagetext" / rel)
        if actual != by_file[rel]:
            raise Void(f"frozen PageText {rel} sha {actual} != P06b {by_file[rel]}")
        h.update(f"{rel} {by_file[rel]}\n".encode())
    return h.hexdigest()


def build_tree(root: Path, rows: list[dict], frozen: Path) -> dict[str, list[str]]:
    """The throwaway derived dir for one run (lane FC2 probe p04's ``build_tree``)."""
    from km.ingest.pagetext import PageText

    local = frozen / "local-only"
    want: dict[str, set[str]] = {}
    sha_of: dict[str, str] = {}
    for r in rows:
        doc = r["image_path"].split("/")[1]
        want.setdefault(doc, set()).add(r["image_path"])
        sha_of[r["image_path"]] = r["image_sha256"]
    for doc, paths in want.items():
        d = root / "pagetext" / doc
        d.mkdir(parents=True)
        for f in sorted((local / "demo-pagetext" / doc).glob("*.json")):
            pt = PageText.model_validate_json(f.read_text(encoding="utf-8"))
            figs = [fg for fg in pt.figures if fg.path in paths]
            ft = {k: v for k, v in pt.figure_text.items() if k not in paths}
            pt = pt.model_copy(update={"figures": figs, "figure_text": ft})
            (d / f.name).write_text(pt.model_dump_json(), encoding="utf-8")
        for p in paths:
            dst = root / p
            dst.parent.mkdir(parents=True, exist_ok=True)
            img = local / "demo-images" / f"{sha_of[p]}.png"
            if sha_file(img) != sha_of[p]:
                raise Void(f"frozen image {img.name} does not hash to its name")
            shutil.copyfile(img, dst)
    return {d: sorted(p) for d, p in want.items()}


# ------------------------------------------------------------------------------ serve identity
def identity_void(pinned: Mapping[str, Any] | None, live: Mapping[str, Any] | None) -> list[str]:
    """Why ``live`` is not the pinned serve — ``[]`` when it is.

    ``compare_serve_identity`` covers ``SERVE_IDENTITY_COMPARED_FIELDS`` (served_id, root,
    max_model_len, vllm_version, cache_dtype, block_size, enable_prefix_caching). It does NOT
    compare ``engine``; this function adds that comparison explicitly (Fable r1 MAJOR-1). An
    unreadable compared field, or an unreadable identity, is a reason too.
    """
    from km.common.serving import compare_serve_identity

    if pinned is None or live is None:
        return ["identity unreadable"]
    changed, unread = compare_serve_identity(dict(pinned), dict(live))
    reasons = [f"{k}: {a!r} -> {b!r}" for k, (a, b) in sorted(changed.items())]
    reasons += [f"{k}: unread" for k in unread]
    if pinned.get("engine") != live.get("engine") or not live.get("engine"):
        reasons.append(f"engine: {pinned.get('engine')!r} -> {live.get('engine')!r}")
    return reasons


def read_identity() -> dict[str, Any] | None:
    from km.common.serving import engine_serve_identity

    return engine_serve_identity(
        ALIAS,
        base_url=os.environ.get("KM_LLM_BASE_URL"),
        api_key=os.environ.get("KM_LLM_API_KEY"),
    )


# ------------------------------------------------------------------------------ the call meter
@dataclass
class CallMeter:
    """Wraps an LLM client's ``ocr_page``: in-flight concurrency, finish_reason, latency."""

    inner: Any
    lock: threading.Lock = field(default_factory=threading.Lock)
    in_flight: int = 0
    max_in_flight: int = 0
    calls: int = 0
    per_path: dict[str, dict] = field(default_factory=dict)

    def ocr_page(self, image: Path, **kw: Any) -> Any:
        with self.lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        t0 = time.monotonic()
        try:
            res = self.inner.ocr_page(image, **kw)
        finally:
            with self.lock:
                self.in_flight -= 1
                self.calls += 1
        key = f"pages/{image.parent.name}/{image.name}"
        with self.lock:
            self.per_path[key] = {
                "finish_reason": getattr(res, "finish_reason", None),
                "client_latency_s": round(time.monotonic() - t0, 3),
            }
        return res


_RESOLVE_LOCK = threading.Lock()


def _locked_resolver_cls() -> type:
    from km.ingest.figure_stage import FigureTargetResolver

    class _LockedResolver(FigureTargetResolver):
        """The production resolver with every ``target`` call serialised (lid.176 is shared)."""

        def target(self, page: int) -> tuple[str | None, int]:
            with _RESOLVE_LOCK:
                return super().target(page)

    return _LockedResolver


# ------------------------------------------------------------------------------ one run
def run_one(
    *,
    run: str,
    rows: list[dict],
    cfg: dict,
    llm: Any,
    frozen: Path,
    workdir: Path,
    k: int,
    pinned_targets: Mapping[str, str | None],
    prepare: Callable[..., Any] | None = None,
) -> tuple[list[dict], dict]:
    """One run of one arm. Returns (per-figure rows, run facts); raises :class:`Void`."""
    from km.ingest import figure_stage as fs
    from km.ingest.pagetext import read_pagetexts

    arm = run[:2]
    prepare = prepare or fs.prepare_figures
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    docs = build_tree(workdir, rows, frozen)
    acfg = copy.deepcopy(cfg)
    acfg.setdefault("ocr", {})["figure_prompt_path"] = ARMS[arm]
    # R-126-7 flipped the shipped [ocr].figure_cut_retry ON: this instrument (and cap_demo, which runs through here)
    # measures the FIRST figure call, so it PINS the retry OFF instead of inheriting a production lever it does not measure
    acfg["ocr"]["figure_cut_retry"] = False
    # lane W5 (R-123-3): and the analyzer WITHHOLD likewise — it changes the first call's disposition, never inherited
    acfg["ocr"]["figure_cut_withhold"] = False
    # OI-1336: production's kept OCR text is never an instrument's (it would land in the store's page directories)
    acfg["ocr"]["keep_cut_bodies"] = False
    meter = CallMeter(llm)
    ctx = SimpleNamespace(
        config=SimpleNamespace(toml=acfg),
        llm=meter,
        derived_dir=workdir,
        raw_dir=workdir,
        heartbeat=lambda: None,
        worker_id=None,
    )

    def _doc(doc: str) -> Any:
        return prepare(doc, ctx, force=True)

    with ThreadPoolExecutor(max_workers=max(1, k), thread_name_prefix=f"fc2-{run}") as ex:
        preps = dict(zip(docs, ex.map(_doc, list(docs)), strict=True))

    stratum = {r["image_path"]: r["stratum"] for r in rows}
    cls: dict[str, str] = {}
    targets: dict[str, str | None] = {}
    calls = 0
    for prep in preps.values():
        calls += prep.calls
        for r in prep.refused:
            cls[r["path"]] = f"refused:{r['reason']}"
        for s in prep.scaffold_only:
            cls[str(s["path"])] = "withheld:scaffold"
        for s in prep.furniture_only:
            cls[str(s["path"])] = "withheld:furniture"
        for t in prep.prompt_targets:
            targets[t["path"]] = t["target"]
    for paths in docs.values():
        for p in paths:
            cls.setdefault(p, "accepted")
    if calls != len(rows):
        raise Void(f"{run}: calls {calls} != sample {len(rows)}")
    if arm == "v1" and targets:
        raise Void(f"{run}: the v1 arm computed {len(targets)} targets (expected none)")
    if arm == "v2" and targets != dict(pinned_targets):
        bad = sorted(
            p
            for p in set(targets) | set(pinned_targets)
            if targets.get(p, "<absent>") != pinned_targets.get(p, "<absent>")
        )
        raise Void(f"{run}: prompt_targets differ from the pinned map on {len(bad)} rows")

    out_rows: list[dict] = []
    fence_bad = 0
    for doc, paths in docs.items():
        pts = read_pagetexts(workdir, doc)
        texts: dict[str, Any] = {}
        md = "\n".join(pt.markdown for pt in pts)
        for pt in pts:
            texts.update(pt.figure_text)
        for p in paths:
            ft = texts.get(p)
            blocks = sum(1 for m in fs.FIGURE_BLOCK_RE.finditer(md) if m.group("path") == p)
            if blocks != (1 if cls[p] == "accepted" else 0):
                fence_bad += 1
            meta = meter.per_path.get(p, {})
            out_rows.append(
                {
                    "run": run,
                    "arm": arm,
                    "path": p,
                    "stratum": stratum[p],
                    "dclass": cls[p],
                    "target": targets.get(p),
                    "finish_reason": meta.get("finish_reason"),
                    "client_latency_s": meta.get("client_latency_s"),
                    "description": "" if ft is None else ft.description,
                }
            )
    if fence_bad:
        raise Void(f"{run}: fence-count invariant failed on {fence_bad} figures")
    # the throwaway tree holds copies of corpus PageText: gone once the rows are read back
    shutil.rmtree(workdir, ignore_errors=True)
    facts = {
        "run": run,
        "arm": arm,
        "prompt_path": ARMS[arm],
        "calls": calls,
        "documents": len(docs),
        "k_documents": k,
        "max_in_flight": meter.max_in_flight,
        "targets_computed": len(targets),
    }
    return out_rows, facts


# ------------------------------------------------------------------------------ rehearsal input
def synthetic_rows(root: Path) -> tuple[list[dict], Path]:
    """One synthetic Russian page with one synthetic Cyrillic-labelled figure (no corpus)."""
    from PIL import Image, ImageDraw, ImageFont

    from km.ingest.pagetext import Figure, PageText

    frozen = root / "synthetic"
    local = frozen / "local-only"
    doc = "0" * 63 + "1"
    img = Image.new("RGB", (480, 240), "white")
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(SYNTH_FONT), 22) if SYNTH_FONT.is_file() else None
    d.rectangle((40, 60, 200, 180), outline="black", width=3)
    d.text((60, 110), "Насос Н-1", fill="black", font=font)
    d.text((240, 110), "Давление 4 бар", fill="black", font=font)
    (local / "demo-images").mkdir(parents=True, exist_ok=True)
    tmp = local / "demo-images" / "tmp.png"
    img.save(tmp)
    sha = sha_file(tmp)
    tmp.rename(local / "demo-images" / f"{sha}.png")
    path = f"pages/{doc}/0001-f01.png"
    md = (
        "Насосная установка подаёт воду в систему отопления здания. Давление в контуре "
        "поддерживается автоматически, а насос включается по сигналу датчика.\n\n"
        f"[[FIGURE {path}]]\n\nНа рисунке показана схема подключения насоса к контуру."
    )
    pt = PageText(page=1, source="native", markdown=md, figures=[Figure(id="p0001-f01", path=path)])
    (local / "demo-pagetext" / doc).mkdir(parents=True, exist_ok=True)
    (local / "demo-pagetext" / doc / "0001.json").write_text(pt.model_dump_json())
    return [{"image_path": path, "image_sha256": sha, "stratum": "R"}], frozen


# ------------------------------------------------------------------------------ stub client
class StubLLM:
    """No-plane client for the dry run and tests: a fixed two-section answer per call."""

    def __init__(self, answer: str | None = None) -> None:
        self.answer = answer or (
            "<<<DESCRIPTION>>>\nA diagram of a pump.\n<<<TRANSCRIPTION>>>\nPump P-1\nFlow 12 m3/h"
        )
        self.prompts: list[str] = []

    def ocr_page(self, image: Path, *, prompt: str, max_tokens: int, **kw: Any) -> Any:
        from km.common.llm import OCRResult

        assert Path(image).is_file(), image
        self.prompts.append(prompt)
        return OCRResult(markdown=self.answer, conf=None, finish_reason="stop")


def make_stub() -> Any:
    """The dry-run client (a seam: tests substitute a failing one)."""
    return StubLLM()


def make_live_client() -> Any:
    """The live client, bound to the model plane EXPORTED in this process (OI-959): both ``KM_LLM_BASE_URL`` and
    ``KM_DISPATCH_URL`` must be set in the process environment (``driver_plane_urls`` raises ``PlaneUrlsRefused``
    otherwise), never taken from the /etc/km/env fallback, where the ``dispatch_url`` guard below could never fire."""
    from km.common.config import driver_plane_urls, load_config
    from km.common.llm import LLMClient

    return LLMClient(driver_plane_urls().apply(load_config()), purpose=PURPOSE)


# ------------------------------------------------------------------------------ main
def _no_db(*_a: Any, **_k: Any) -> Any:
    raise AssertionError("fc2_demo: a DB engine was requested (the driver must never touch a DB)")


def guard_no_db() -> Callable[[], None]:
    """Unset KM_DATABASE_URL and make ``get_engine`` raise; returns the restorer."""
    import km.common.db as _db

    saved_env = os.environ.pop("KM_DATABASE_URL", None)
    saved_fn = _db.get_engine
    _db.get_engine = _no_db  # type: ignore[assignment]

    def restore() -> None:
        _db.get_engine = saved_fn  # type: ignore[assignment]
        if saved_env is not None:
            os.environ["KM_DATABASE_URL"] = saved_env

    return restore


def write_jsonl(path: Path, rows: Iterable[dict]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    path.write_text(data, encoding="utf-8")
    return hashlib.sha256(data.encode()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--llm", choices=("live", "stub"), required=True)
    ap.add_argument("--frozen-root", type=Path, default=DEFAULT_FROZEN)
    ap.add_argument("--runs", default=",".join(DEFAULT_RUNS))
    ap.add_argument(
        "--pidfile",
        type=Path,
        help="write this process's pid here as main()'s first act (the only legal stop handle)",
    )
    ap.add_argument(
        "--rehearse",
        action="store_true",
        help="synthetic figure, one call per arm (D-IMPL-285); no sample image",
    )
    a = ap.parse_args(argv)
    if a.pidfile is not None:  # FIRST act: the live pid (never `$!` of a setsid parent)
        a.pidfile.parent.mkdir(parents=True, exist_ok=True)
        a.pidfile.write_text(f"{os.getpid()}\n")
    if a.llm == "live" and not a.rehearse and a.runs != ",".join(DEFAULT_RUNS):
        ap.error(f"a live demonstration runs the pinned order {','.join(DEFAULT_RUNS)} only")

    restore_db = guard_no_db()
    from km.evalx.adapters_live_retrieval import resolve_fanout_width
    from km.ingest import figure_stage as fs
    from km.ingest import langdetect as ld

    original_resolver = fs.FigureTargetResolver

    toml = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    toml_sha = sha_file(REPO / "km.toml")
    runs = [r.strip() for r in a.runs.split(",") if r.strip()]
    for r in runs:
        if r[:2] not in ARMS:
            ap.error(f"unknown run {r!r}: names start v1/v2")
    pins = json.loads(PINS.read_text())
    root: Path = a.run_root
    (root / "local-only").mkdir(parents=True, exist_ok=True)
    log: dict[str, Any] = {
        "schema": "fc2-run-log/1",
        "mode": "rehearse" if a.rehearse else "run",
        "llm": a.llm,
        "purpose": PURPOSE,
        "km_toml_sha256": toml_sha,
        "runs": [],
        "void": None,
    }

    # inputs + pins (VOID before any call)
    try:
        for arm, rel in ARMS.items():
            got = sha_file(REPO / rel)
            if got != pins["prompt_sha256"][arm]:
                raise Void(f"prompt {rel} sha {got} != pinned {pins['prompt_sha256'][arm]}")
        if a.rehearse:
            rows, frozen = synthetic_rows(root / "local-only")
            pinned_targets = {rows[0]["image_path"]: "ru"}
            runs = ["v1r", "v2r"]
        else:
            frozen = a.frozen_root
            got = frozen_manifest_sha(frozen)
            if got != pins["frozen_sample_manifest_sha256"]:
                raise Void(f"frozen tree sha {got} != pinned")
            rows = load_sample(frozen)
            pinned_targets = json.loads(PINNED_TARGETS.read_text())
        k, caps, mode = resolve_fanout_width([ALIAS], toml, None)
        log.update({"k": k, "caps": caps, "dispatcher_mode": mode, "sample_rows": len(rows)})
        if a.llm == "live":
            from km.common.config import PlaneUrlsRefused

            try:
                client: Any = make_live_client()
            except PlaneUrlsRefused as exc:
                raise Void(f"{exc}: the driver must self-admit via /acquire") from exc
            if not client.dispatch_url:
                raise Void("KM_DISPATCH_URL is not set: the driver must self-admit via /acquire")
            pinned_id = pins["serve_identity"]
        else:
            client = make_stub()
            pinned_id = None
        # lid.176 on the main thread, then every target resolution under one lock
        ld._get_model()  # lid.176 singleton on the main thread before any pool starts
        fs.FigureTargetResolver = _locked_resolver_cls()  # type: ignore[misc]

        all_rows: list[dict] = []
        for run in runs:
            start = read_identity() if a.llm == "live" else None
            if a.llm == "live":
                why = identity_void(pinned_id, start)
                if why:
                    raise Void(f"{run} start identity: {why}")
            t0 = time.time()
            r_rows, facts = run_one(
                run=run,
                rows=rows,
                cfg=toml,
                llm=client,
                frozen=frozen,
                workdir=root / "local-only" / "work" / run,
                k=k,
                pinned_targets=pinned_targets,
            )
            end = read_identity() if a.llm == "live" else None
            if a.llm == "live":
                why = identity_void(pinned_id, end)
                if why:
                    raise Void(f"{run} end identity: {why}")
            facts.update(
                {"wall_s": round(time.time() - t0, 1), "identity_start": start, "identity_end": end}
            )
            log["runs"].append(facts)
            all_rows += r_rows
            print(
                f"[fc2] {run}: calls {facts['calls']} k {k} max_in_flight "
                f"{facts['max_in_flight']} wall {facts['wall_s']} s",
                flush=True,
            )
        sha = write_jsonl(root / "local-only" / "figures.jsonl", all_rows)
        log["local_only"] = {"figures.jsonl": sha, "rows": len(all_rows)}
        if a.rehearse:
            # synthetic figure only: its labels are safe to commit (no sample image was read)
            log["rehearsal"] = {
                r["run"]: {
                    "dclass": r["dclass"],
                    "target": r["target"],
                    "finish_reason": r["finish_reason"],
                    "dlang": ld.caption_language(r["description"], toml),
                }
                for r in all_rows
            }
    except Void as exc:
        log["void"] = str(exc)
        print(f"[fc2] VOID: {exc}", file=sys.stderr, flush=True)
    except Exception as exc:  # noqa: BLE001 — a transport/admission failure the stage raised
        log["void"] = f"escaped {type(exc).__name__}: {exc}"
        print(f"[fc2] VOID: {log['void']}", file=sys.stderr, flush=True)
    finally:
        fs.FigureTargetResolver = original_resolver  # type: ignore[misc]
        restore_db()
        if sha_file(REPO / "km.toml") != toml_sha:
            log["void"] = (log["void"] or "") + " | km.toml changed during the run"
        (root / "run_log.json").write_text(json.dumps(log, indent=1, sort_keys=True, default=str))
    return 0 if log["void"] is None else 3


if __name__ == "__main__":
    sys.exit(main())
