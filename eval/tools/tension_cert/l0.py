"""OI-380 stage 2, CARD 1 — the L0 prevalence pre-pilot run kit (lane T380, session 132).

Registered by eval/reports/session-132/t380/PLAN-oi380-stage2.txt §2: draw 300 in-scope packable tensions UNIFORMLY
from the 11,455-row frame (seeded), two BLIND rater passes (fresh salt + seed each), a third pass on splits, ``u``
dropped, the real known-genuine canaries and the 66-row gold floor interleaved, every rater-g item owner-confirmed
(D-g); PROCEED iff g x 300 >= k x n_judged (c6_l0_card.l0), NO READING on a void (a real known-genuine canary called
``s`` by BOTH passes, or more than 10 % ``u`` among the 300).

The RATER is Opus 5.5 (``AGENT_MODEL``) since owner ruling R-133-2 (eval/reports/session-133/owner-rulings.txt: labelling
is not review; Fable stays the model for every REVIEW). The persisted keys ``fable_g`` / ``fable_g_items`` (score.json, the
owner-packet manifest, the L0-VERDICT line) keep their historical names; they count the RATER's g items.

Pure over files except ``frame`` (a READ-ONLY read of the CLONE — never ``km``). Every text-bearing output goes under
``<run>/local-only/``; stdout and the ``<run>/*.json`` manifests carry COUNTS + sha256 only (lane rule 28 / CLAUDE.md
"counts only before a PREREG tag"). Model calls: none — the labels come from the confined rater agent
(``oi380-rater``) the CONTROLLER dispatches with one prompt FILE path per batch.

    (every --run command also takes --record DIR: its counts-only manifest is copied to the TRACKED record dir)
    python -m tension_cert.l0 frame        --run R --expect-db km_t380l0
    python -m tension_cert.l0 draw         --run R
    python -m tension_cert.l0 canaries     --run R
    python -m tension_cert.l0 pack         --run R --pass 1|2 [--round 1|2]
    python -m tension_cert.l0 supersede    --run R --pass N --batch B --transcript T   (retire a dead transcript)
    python -m tension_cert.l0 check-wave   --run R --pass N
    python -m tension_cert.l0 audit        --run R --pass N --transcripts DIR [--transcripts DIR ...]
    python -m tension_cert.l0 ingest       --run R --pass N
    python -m tension_cert.l0 pack-third   --run R
    python -m tension_cert.l0 owner-packet --run R
    python -m tension_cert.l0 owner-confirm --run R            (interactive; no DB)
    python -m tension_cert.l0 score        --run R
    python -m tension_cert.l0 check-agent  --installed PATH
    python -m tension_cert.l0 stub-rate    --run R --pass N --truth T --mode MODE   (REHEARSAL ONLY)
    python -m tension_cert.l0 stub-owner   --run R --confirm all|none                (REHEARSAL ONLY)

THE OPUS CALIBRATION PILOT (lane L0P, session 133; plan Rev 4.3, rule ``PILOT_RULE_ID``; owner R-133-7) runs on its OWN
run root carrying a ``PILOT`` marker: ``canaries`` (the same 17 real + 66 floor rows), then ``pilot-pack`` per pass (all
83 rows as the items, 3 batches, a pilot salt + seed per pass), the unchanged ``check-wave`` / ``audit`` / ``supersede``
/ ``ingest``, then ``pilot-score`` (the registered PROCEED / STOP / NO READING line + the card's keyed lines):
    python -m tension_cert.l0 pilot-pack   --run R --pass 1|2 [--round 1|2]
    python -m tension_cert.l0 pilot-score  --run R
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import random
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tension_cert import labelpack as LP
from tension_cert import labels as L
from tension_cert.draw import cell_key, cell_of, in_scope
from tension_cert.frame import FrameRefused

REPO = Path(__file__).resolve().parents[3]
T380 = REPO / "eval/reports/session-132/t380"
CENSUS_JSON = T380 / "probes/b1_tension_census.json"
C6 = T380 / "probes/c6_l0_card.py"
RUBRIC = REPO / "eval/packs/tension-cert/rubric-labeller-v1.md"
RUBRIC_SHA256 = "dec7036da35ed1614f51a35a3fe5595a5b23e5b6614dbfd200df320c3f5df6cc"
AGENT_TEMPLATE = T380 / "l0/agent/oi380-rater.md"
AGENT_NAME = "oi380-rater"
AGENT_TOOLS = frozenset({"Read", "Write"})
#: Owner R-133-2: the L0 rater is Opus 5.5 (was claude-fable-5-1 through session 132).
AGENT_MODEL = "claude-opus-5-5"
FLOOR_PAIRS = REPO / "eval/gold/contradiction/pairs.jsonl"
FLOOR_PAIRS_SHA256 = "5c96d55b03c57037f9a7d17062d7379a71c12ad098b801d2cc46f3f63b9e721c"
#: The stage-1 REAL canaries (pilot tensions both passes agreed on; PROVISIONAL labels, 1 genuine / 16 spurious) and
#: their canon windows — local-only files in the MAIN checkout's session-116 run root, read (never written), sha-pinned.
S116 = Path("/home/user/source/agentkm/eval/reports/session-116/lanes/t380/run")
REAL_CANARIES = S116 / "p01-pilot/local-only/real-canaries.jsonl"
REAL_CANARIES_SHA256 = "25d184b9fd688af6c11392e71526e7f03d5ae8d22cdd9a037e701cdd83389749"
REAL_WINDOWS = S116 / "w00-frame/local-only/frame-windows.json"
REAL_WINDOWS_SHA256 = "fc6689c3079590828680d7b0edcf91e9a5ad2555d45bddd6cbf0976c19bc58d1"
MANIFEST = Path("/home/user/source/agentkm/eval/real/corpus/manifest.json")
WAIVED_BUCKETS = ("S128O", "S128V")

L0_N = 300
#: The registered L0 draw seed (PLAN §2 "seeded"; recorded in the plan at Rev 5). Uniform, no stratification.
L0_SEED = 3801325
BATCH_SIZE = 25
U_MAX = 0.10
#: THE OPUS CALIBRATION PILOT (plan Rev 4.3, registered before any pilot label; Fable r7 MAJOR-1; owner R-133-7).
PILOT_RULE_ID = "l0p-opus-calibration-v1"
#: m: PROCEED needs genuine-side misses <= m of the 24 genuine-side judgments (12 genuine rows x 2 passes). m = 3 keeps
#: the one-sided 95 % upper bound on P(s | genuine) at 0.292, inside card 1's decisive region <= 0.30
#: (eval/reports/session-133/l0s/pilot_slice.out "PILOT-BOUND misses=3"; c5_noise_grid.out "L0EDGE").
PILOT_M = 3
#: 83 rows -> 3 batches of 28 / 28 / 27 per pass (an L0 round batch is 25 items + 6-7 canaries = 31-32).
PILOT_BATCH_SIZE = 28
PILOT_U_MAX = 0.10
#: The pilot round: 1, or 2 = the ONE re-label of a NO READING slice (owner question first: it spends 166 more acts).
PILOT_MAX_ROUND = 2
#: C0 NO READING: "the L0 batches are re-labelled ONCE with fresh seeds" — round 1, then at most round 2.
MAX_ROUND = 2
#: Counts-only manifests copied to the TRACKED record dir (Fable kit r1 MINOR-3) — never a label, an id or a text.
RECORDED = (
    "draw",
    "canaries",
    "pack",
    "pack-third",
    "audit",
    "ingest",
    "supersede",
    "score",
    "pilot-pack",
    "pilot-score",
)
#: Fable kit r2 MAJOR-1 / MINOR-1: these two are STEPS that may legitimately be re-run (a quarantined audit before a
#: supersede + re-dispatch; a score that lands AWAITING OWNER before the sitting completes). Their record is the FINAL
#: outcome only — written once, when ``final_outcome`` is true; a non-final run writes no record and is not refused.
RECORD_ON_FINAL = ("audit", "score")


def final_outcome(cmd: str, res: Mapping[str, Any]) -> bool:
    if cmd == "audit":
        return not res["quarantine"] and not res["no_transcript"] and res["clean"] == res["batches"]
    if cmd == "score":
        return res["verdict"] != "AWAITING OWNER"
    return True


FLOOR_N_SPURIOUS = (
    55  # all 66 floor rows: the 11 rule-g + all 55 rule-s (PLAN §2 "the 66-row floor")
)
REPLY_TOOLS = frozenset({"SubagentHandback"})


class L0Refused(RuntimeError):
    """A kit step refused; nothing past the refusal was written."""


# ---------------------------------------------------------------------------------------------- small helpers
def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _wj(p: Path, obj: Any) -> str:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    return sha(p)


def _rj(p: Path) -> Any:
    if not p.is_file():
        raise L0Refused(f"missing input {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _pin(p: Path, want: str, what: str) -> None:
    if not p.is_file():
        raise L0Refused(f"{what} missing at {p}")
    got = sha(p)
    if got != want:
        raise L0Refused(f"{what} sha256 {got[:16]}… != pinned {want[:16]}…")


def rehearsal(run: Path) -> bool:
    """A run root carrying a ``REHEARSAL`` marker admits the stub rater / stub owner / synthetic canaries — and is
    refused by the one step that reads a real store (``frame``)."""
    return (run / "REHEARSAL").is_file()


def require_rehearsal(run: Path, what: str) -> None:
    if not rehearsal(run):
        raise L0Refused(f"{what} is REHEARSAL-ONLY: {run}/REHEARSAL is absent")


def pilot(run: Path) -> bool:
    """A run root carrying a ``PILOT`` marker is the Opus calibration pilot's: the round's ``pack`` refuses it and the
    ``pilot-*`` steps refuse every other root."""
    return (run / "PILOT").is_file()


def require_pilot(run: Path, what: str) -> None:
    if not pilot(run):
        raise L0Refused(f"{what} is PILOT-ONLY: {run}/PILOT is absent")


def lo(run: Path) -> Path:
    return run / "local-only"


def pass_dir(run: Path, n: int | str) -> Path:
    return lo(run) / f"pass-{n}"


def c6():
    spec = importlib.util.spec_from_file_location("c6_l0_card", C6)
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ---------------------------------------------------------------------------------------------- the frame
def census_cells(census: Path = CENSUS_JSON) -> dict[str, int]:
    """In-scope cell -> PACKABLE count, from the committed census (b1_tension_census.json "cell_item_audit")."""
    audit = json.loads(census.read_text())["cell_item_audit"]
    out = {}
    for c, v in audit.items():
        tt, ps = c.split("/")
        if in_scope({"ttype": tt, "pair_script": ps}):
            out[c] = int(v["packable"])
    return dict(sorted(out.items()))


def frame_filter(
    snaps: Sequence[Mapping[str, Any]], needs_reeval: set[str]
) -> list[Mapping[str, Any]]:
    return [s for s in snaps if in_scope(s) and s["tension_id"] not in needs_reeval]


def frame_cells(frame: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return dict(sorted(Counter(cell_key(cell_of(s)) for s in frame).items()))


def assert_frame_matches(got: Mapping[str, int], want: Mapping[str, int]) -> None:
    """Refuse a frame that is not the census's (PLAN C2: the 11,455 packable in-scope frame)."""
    if dict(got) != dict(want):
        diff = {
            c: (got.get(c, 0), want.get(c, 0))
            for c in sorted(set(got) | set(want))
            if got.get(c, 0) != want.get(c, 0)
        }
        raise L0Refused(
            f"frame {sum(got.values())} != census {sum(want.values())}; per-cell (frame, census) {diff}"
        )


def cmd_frame(a) -> dict:
    from sqlalchemy import text

    if rehearsal(a.run):
        raise L0Refused("frame reads a real clone: refusing a REHEARSAL run root")

    from km.common.config import load_config
    from km.common.db import make_engine
    from tension_cert import frame as FR

    waived = [
        f["sha256"]
        for f in json.loads(MANIFEST.read_text())["files"]
        if f.get("bucket") in WAIVED_BUCKETS
    ]
    from km.common.config import driver_dsn

    driver_dsn(allow_production=False)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    eng = make_engine()
    with eng.connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        db = FR.assert_database(conn, a.expect_db)
        n_w = int(
            conn.execute(
                text("SELECT count(*) FROM km.documents WHERE sha256 = ANY(CAST(:s AS text[]))"),
                {"s": waived},
            ).scalar_one()
        )
        if n_w:
            raise L0Refused(f"{n_w} of the {len(waived)} waived documents (R-131-4) are on {db}")
        rows = conn.execute(
            text(
                "SELECT tension_id::text, needs_reeval FROM km.tensions"
                " WHERE status = 'open' AND NOT dismissed_spurious ORDER BY 1"
            )
        ).all()
        nr = {r[0] for r in rows if r[1]}
        ids = [r[0] for r in rows if not r[1]]
        snaps, windows, stats = FR.build(conn, ids, canon_dir=load_config().canon_dir, pad=a.pad)
        conn.execute(text("ROLLBACK"))
    frame = frame_filter(snaps, nr)
    got = frame_cells(frame)
    assert_frame_matches(got, census_cells())
    fp = lo(a.run) / "frame-packs.jsonl"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in frame), encoding="utf-8"
    )
    keep = {p["claim_id"] for s in frame for p in s["poles"]}
    wsha = _wj(lo(a.run) / "frame-windows.json", {k: v for k, v in windows.items() if k in keep})
    return {
        "database": db,
        "waived_present": n_w,
        "open": len(rows),
        "needs_reeval": len(nr),
        "frame": len(frame),
        "cells": got,
        "stats": dict(stats),
        "frame_packs_sha256": sha(fp),
        "frame_windows_sha256": wsha,
    }


# ---------------------------------------------------------------------------------------------- the draw
def draw_ids(
    frame: Sequence[Mapping[str, Any]], *, n: int = L0_N, seed: int = L0_SEED
) -> list[str]:
    ids = sorted(str(s["tension_id"]) for s in frame)
    if len(set(ids)) != len(ids):
        raise L0Refused("the frame carries a duplicate tension id")
    if len(ids) < n:
        raise L0Refused(f"frame {len(ids)} < draw {n}")
    return sorted(random.Random(f"{seed}|l0-draw").sample(ids, n))


def cmd_draw(a) -> dict:
    fpath = lo(a.run) / "frame-packs.jsonl"
    frame = _jsonl(fpath)
    assert_frame_matches(frame_cells(frame), census_cells())
    ids = draw_ids(frame)
    s = _wj(lo(a.run) / "l0-ids.json", ids)
    by = {t["tension_id"]: t for t in frame}
    return {
        "frame": len(frame),
        "drawn": len(ids),
        "seed": L0_SEED,
        "drawn_per_cell": frame_cells([by[t] for t in ids]),
        "l0_ids_sha256": s,
        "frame_packs_sha256": sha(fpath),
    }


# ---------------------------------------------------------------------------------------------- the canaries
def cmd_canaries(a) -> dict:
    from tension_cert import canary as CN

    _pin(FLOOR_PAIRS, FLOOR_PAIRS_SHA256, "the gold floor pairs")
    real_src = a.real_canaries or REAL_CANARIES
    win_src = a.real_windows or REAL_WINDOWS
    if a.real_canaries is not None or a.real_windows is not None:
        require_rehearsal(a.run, "a synthetic real-canary source")
    else:
        _pin(REAL_CANARIES, REAL_CANARIES_SHA256, "the stage-1 real canaries")
        _pin(REAL_WINDOWS, REAL_WINDOWS_SHA256, "the stage-1 canon windows")
    real = _jsonl(real_src)
    allw = json.loads(win_src.read_text(encoding="utf-8"))
    floor = CN.floor_snapshots(_jsonl(FLOOR_PAIRS), n_spurious=FLOOR_N_SPURIOUS, seed=L0_SEED)
    rows = [dict(r) for r in real] + floor
    win = {
        p["claim_id"]: allw[p["claim_id"]]
        for r in real
        for p in r["poles"]
        if p["claim_id"] in allw
    }
    missing = sum(1 for r in real for p in r["poles"] if p["claim_id"] not in allw)
    if missing and not rehearsal(a.run):
        raise L0Refused(f"{missing} real-canary pole(s) have no canon window")
    cp = lo(a.run) / "canaries.jsonl"
    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    ws = _wj(lo(a.run) / "canary-windows.json", win)
    return {
        "per_kind": dict(sorted(Counter(r["kind"] for r in rows).items())),
        "canaries_sha256": sha(cp),
        "canary_windows_sha256": ws,
        "real_labels": "PROVISIONAL (stage-1 Fable-unanimous) unless owner-confirmed in local-only/canary-truth.json",
    }


# ---------------------------------------------------------------------------------------------- the batches
def prompt_text(prompt: Path, batch: Path, out: Path) -> str:
    return (
        "OI-380 L0 tension labelling — ONE batch. You are a stateless labeller.\n"
        f"1. Read the rubric file: {RUBRIC}\n"
        f"2. Read the batch file: {batch}\n"
        "3. Label EVERY item in the batch exactly once, following the rubric's one question and its reply format.\n"
        f"4. Write ONLY the JSON array (nothing else) to: {out}\n"
        "5. Read no other file and write no other file. Hand back COUNTS ONLY: the number of items you labelled and the\n"
        "   number per label (g / s / u). Never an item id, a label per item, a quote or any text from the batch.\n"
        f"(prompt file: {prompt})\n"
    )


def salt_seed(rnd: int, n: int | str) -> tuple[str, int]:
    """Fable kit r1 MINOR-1: the round is folded into BOTH the salt and the seed, so a round-2 re-label (C0 NO READING)
    sends fresh item ids in fresh batch compositions over the SAME drawn 300."""
    if not 1 <= rnd <= MAX_ROUND:
        raise L0Refused(f"round {rnd}: C0 permits round 1 and ONE re-label (round 2) only")
    return f"l0|{L0_SEED}|round-{rnd}|pass-{n}", L0_SEED + 10 * rnd + int(n)


def _write_pass(run: Path, n: int | str, batches, keymap, rnd: int) -> dict[str, Any]:
    LP.assert_blind(batches)
    d = pass_dir(run, n)
    if d.exists() and any(d.iterdir()):
        raise L0Refused(f"{d} already holds a pass — a pass is packed once")
    (d / "out").mkdir(parents=True, exist_ok=True)
    shas, prompts = {}, {}
    for bid, items in batches:
        bp = d / f"{bid}.json"
        bp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        shas[bid] = sha(bp)
        pp = d / f"{bid}.prompt.txt"
        pp.write_text(prompt_text(pp, bp, d / "out" / f"{bid}.json"), encoding="utf-8")
        prompts[bid] = sha(pp)
    _wj(d / "keymap.json", keymap)
    _wj(d / "round.json", {"round": rnd})
    _wj(d / "sent.json", {b: [it["item_id"] for it in its] for b, its in batches})
    (d / "dispatch.txt").write_text(
        "".join(f"{d / f'{b}.prompt.txt'}\n" for b, _ in batches), encoding="utf-8"
    )
    return {
        "pass": n,
        "batches": len(batches),
        "per_kind": dict(sorted(Counter(v["kind"] for v in keymap.values()).items())),
        "batch_sha256": shas,
        "prompt_sha256": prompts,
        "keymap_sha256": sha(d / "keymap.json"),
        "rubric_sha256": RUBRIC_SHA256,
        "round": rnd,
        "dispatch_list": str(d / "dispatch.txt"),
    }


def _inputs(run: Path) -> tuple[list[dict], list[dict], dict[str, str]]:
    frame = {s["tension_id"]: s for s in _jsonl(lo(run) / "frame-packs.jsonl")}
    ids = _rj(lo(run) / "l0-ids.json")
    cans = _jsonl(lo(run) / "canaries.jsonl")
    win = dict(_rj(lo(run) / "frame-windows.json"))
    win.update(_rj(lo(run) / "canary-windows.json"))
    return [frame[t] for t in ids], cans, win


def cmd_pack(a) -> dict:
    _pin(RUBRIC, RUBRIC_SHA256, "the labeller rubric")
    if pilot(a.run):
        raise L0Refused("a PILOT run root: the round's pack refuses it (use pilot-pack)")
    if a.pass_no not in (1, 2):
        raise L0Refused("pack builds pass 1 or 2 (the third pass is pack-third)")
    salt, seed = salt_seed(a.round, a.pass_no)
    items, cans, win = _inputs(a.run)
    batches, keymap = LP.build_batches(
        items, cans, win, salt=salt, seed=seed, batch_size=BATCH_SIZE
    )
    return _write_pass(a.run, a.pass_no, batches, keymap, a.round)


# ---------------------------------------------------------------------------------------------- outputs
def validate_batch(rows: Any, sent: Sequence[str]) -> dict[str, str]:
    """The per-batch output schema: a JSON ARRAY of ``{"item_id", "label"}`` objects (no other key), every sent item
    exactly once, label in g / s / u. Raises ``labels.LabelError``."""
    if not isinstance(rows, list):
        raise L.LabelError("output is not a JSON array")
    for r in rows:
        if not isinstance(r, dict) or set(r) != {"item_id", "label"}:
            raise L.LabelError("an output row is not exactly {item_id, label}")
    return L._validated("batch", rows, sent)  # noqa: SLF001 — the shared validator of record


def _outputs(run: Path, n: int | str) -> tuple[dict[str, dict[str, str]], list[str], list[str]]:
    d = pass_dir(run, n)
    sent = _rj(d / "sent.json")
    ok, missing, bad = {}, [], []
    for b, ids in sorted(sent.items()):
        p = d / "out" / f"{b}.json"
        if not p.is_file():
            missing.append(b)
            continue
        try:
            ok[b] = validate_batch(json.loads(p.read_text(encoding="utf-8")), ids)
        except (L.LabelError, json.JSONDecodeError):
            bad.append(b)
    return ok, missing, bad


def cmd_check_wave(a) -> dict:
    ok, missing, bad = _outputs(a.run, a.pass_no)
    res = {"pass": a.pass_no, "valid": len(ok), "missing": missing, "invalid": bad}
    if missing or bad:
        res["action"] = (
            "re-dispatch the missing / invalid batches ONLY (move an invalid output aside first)"
        )
    return res


# ---------------------------------------------------------------------------------------------- confinement
def classify_calls(
    rows: Sequence[Mapping[str, Any]], allowed_read: set[str], allowed_write: set[str]
) -> list[str]:
    """Every tool call of one rater transcript -> OUT-OF-BOUNDS classes (empty = clean). Counts, never content."""
    bad: list[str] = []
    for r in rows:
        if r.get("type") != "assistant":
            continue
        for c in r.get("message", {}).get("content", []) or []:
            if not isinstance(c, dict) or c.get("type") != "tool_use":
                continue
            name = c.get("name", "?")
            fp = (c.get("input") or {}).get("file_path")
            if name in REPLY_TOOLS:
                continue
            if name == "Read" and fp in allowed_read:
                continue
            if name == "Write" and fp in allowed_write:
                continue
            bad.append(
                "Read outside prompt / rubric / batch"
                if name == "Read"
                else "Write outside its one output"
                if name == "Write"
                else f"tool {name} (only Read / Write)"
            )
    return bad


def written_sha(rows: Sequence[Mapping[str, Any]], out_paths: set[str]) -> str | None:
    """Fable kit r3 MINOR-2: the sha256 of the content the transcript's LAST Write to its batch output wrote (UTF-8 —
    the harness writes the Write content's bytes; l0/probes/write-tie-real.out: 45 of 45 real rater writes tie)."""
    h = None
    for r in rows:
        if r.get("type") != "assistant":
            continue
        for c in r.get("message", {}).get("content", []) or []:
            if isinstance(c, dict) and c.get("type") == "tool_use" and c.get("name") == "Write":
                i = c.get("input") or {}
                if i.get("file_path") in out_paths and isinstance(i.get("content"), str):
                    h = hashlib.sha256(i["content"].encode("utf-8")).hexdigest()
    return h


def first_user_text(rows: Sequence[Mapping[str, Any]]) -> str:
    for r in rows:
        if r.get("type") == "user":
            c = r.get("message", {}).get("content")
            if isinstance(c, list):
                c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
            return (c if isinstance(c, str) else "").strip()
    return ""


def agent_type_of(f: Path) -> str:
    try:
        return json.loads(f.with_suffix(".meta.json").read_text(encoding="utf-8")).get(
            "agentType", "?"
        )
    except (OSError, json.JSONDecodeError):
        return "?"


def _prompts(d: Path, sent: Mapping[str, Any]) -> dict[str, str]:
    p = {str(d / f"{b}.prompt.txt"): b for b in sent}
    p.update({str((d / f"{b}.prompt.txt").resolve()): b for b in sent})
    return p


def superseded_path(run: Path, n: int | str) -> Path:
    return run / f"superseded-pass-{n}.json"


def supersede(run: Path, n: int | str, batch: str, transcript: Path) -> dict[str, Any]:
    """Fable kit r1 MAJOR-1: RETIRE a dead / quarantined rater transcript before its batch is re-dispatched. The
    transcript must be one of THIS batch's (its first user text = the batch's prompt path); its resolved path + sha256
    go to ``superseded-pass-N.json`` (one row per retirement), the batch's output (if any) is moved aside, and ``audit``
    then skips exactly that file at exactly that sha. Two LIVE transcripts for one batch are still a twin."""
    d = pass_dir(run, n)
    sent = _rj(d / "sent.json")
    if batch not in sent:
        raise L0Refused(f"batch {batch} is not in pass {n}")
    tp = transcript.resolve()
    if not tp.is_file():
        raise L0Refused(f"no transcript at {tp}")
    rows = [json.loads(x) for x in tp.read_text(encoding="utf-8").splitlines() if x.strip()]
    if _prompts(d, {batch: 1}).get(first_user_text(rows)) != batch:
        raise L0Refused(f"{tp.name} is not a transcript of pass {n} batch {batch}")
    sp = superseded_path(run, n)
    done = _rj(sp) if sp.is_file() else []
    row = {"batch": batch, "transcript": str(tp), "sha256": sha(tp)}
    if row in done:
        raise L0Refused(f"{tp.name} is already superseded")
    out = d / "out" / f"{batch}.json"
    moved = None
    if out.is_file():
        aside = d / "out" / "aside"
        aside.mkdir(exist_ok=True)
        moved = aside / f"{batch}.{len(done) + 1}.json"
        out.rename(moved)
    done.append(row)
    _wj(sp, done)
    return {
        "pass": n,
        "batch": batch,
        "superseded_n": len(done),
        "output_moved_aside": moved is not None,
    }


def cmd_supersede(a) -> dict:
    return supersede(a.run, a.pass_no, a.batch, a.transcript)


def audit(run: Path, n: int | str, transcripts: Sequence[Path]) -> dict[str, Any]:
    d = pass_dir(run, n)
    sent = _rj(d / "sent.json")
    prompts = _prompts(d, sent)
    sp = superseded_path(run, n)
    retired = {(r["transcript"], r["sha256"]) for r in (_rj(sp) if sp.is_file() else [])}
    skipped = 0
    seen: dict[str, list[tuple[list[dict], str]]] = {}
    for root in transcripts:
        for f in sorted(Path(root).rglob("*.jsonl")):
            if (str(f.resolve()), sha(f)) in retired:
                skipped += 1
                continue
            try:
                rows = [
                    json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()
                ]
            except (OSError, json.JSONDecodeError):
                continue
            b = prompts.get(first_user_text(rows))
            if b is not None:
                seen.setdefault(b, []).append((rows, agent_type_of(f)))
    classes: Counter = Counter()
    quarantine, no_transcript = [], []
    written: dict[str, str] = {}
    for b in sorted(sent):
        got = seen.get(b, [])
        if not got:
            no_transcript.append(b)
            continue
        ar = {
            str(x)
            for p in (d / f"{b}.prompt.txt", RUBRIC, d / f"{b}.json")
            for x in (p, p.resolve())
        }
        aw = {str(d / "out" / f"{b}.json"), str((d / "out" / f"{b}.json").resolve())}
        bad: list[str] = []
        if len(got) > 1:
            bad.append("more than one transcript for the batch (twin)")
        for rows, typ in got:
            if typ != AGENT_NAME:
                bad.append(f"agent type {typ} (not {AGENT_NAME})")
            bad += classify_calls(rows, ar, aw)
        if len(got) == 1:
            # the CODE tie: the output on disk must be exactly what the LIVE transcript wrote
            ws = written_sha(got[0][0], aw)
            out = d / "out" / f"{b}.json"
            if ws is None:
                bad.append("the live transcript never Wrote its output")
            elif not out.is_file() or sha(out) != ws:
                bad.append(
                    "output bytes are not the live transcript's Write (a superseded / foreign writer)"
                )
            else:
                written[b] = ws
        classes.update(bad)
        if bad:
            quarantine.append(b)
    return {
        "pass": n,
        "batches": len(sent),
        "clean": len(sent) - len(quarantine) - len(no_transcript),
        "quarantine": quarantine,
        "no_transcript": no_transcript,
        "classes": dict(classes),
        "superseded_skipped": skipped,
        "written_sha256": dict(sorted(written.items())),
    }


def cmd_audit(a) -> dict:
    res = audit(a.run, a.pass_no, a.transcripts)
    _wj(a.run / f"audit-pass-{a.pass_no}.json", res)
    return res


# ---------------------------------------------------------------------------------------------- ingest / third
def ingest(run: Path, n: int | str) -> dict[str, Any]:
    d = pass_dir(run, n)
    ok, missing, bad = _outputs(run, n)
    if missing or bad:
        raise L0Refused(
            f"pass {n}: {len(missing)} missing / {len(bad)} invalid batch outputs — check-wave first"
        )
    au = run / f"audit-pass-{n}.json"
    if not au.is_file() or _rj(au)["clean"] != _rj(au)["batches"]:
        raise L0Refused(
            f"pass {n}: no CLEAN confinement audit (audit-pass-{n}.json) — run audit first"
        )
    if _rj(au).get("stub") and not rehearsal(run):
        raise L0Refused(
            f"pass {n}: the audit record is a STUB's and this is not a rehearsal run root"
        )
    ws = _rj(au).get("written_sha256") or {}
    tie = [b for b in sorted(ok) if ws.get(b) != sha(d / "out" / f"{b}.json")]
    if tie:
        raise L0Refused(
            f"pass {n}: {len(tie)} batch output(s) are not the bytes the audited live transcript wrote ({tie}) —"
            " re-dispatch, never copy an output back"
        )
    keymap = _rj(d / "keymap.json")
    items, cans = {}, {}
    for got in ok.values():
        for iid, lab in got.items():
            k = keymap[iid]
            (cans if k["kind"] in L.CANARY_KINDS else items)[k["tension_id"]] = lab
    s = _wj(d / "labels.json", {"labels": items, "canary_labels": cans})
    return {"pass": n, "items": len(items), "canaries": len(cans), "labels_sha256": s}


def cmd_ingest(a) -> dict:
    return ingest(a.run, a.pass_no)


def _labels(run: Path, n: int | str) -> dict[str, Any]:
    return _rj(pass_dir(run, n) / "labels.json")


def cmd_pack_third(a) -> dict:
    p1, p2 = _labels(a.run, 1)["labels"], _labels(a.run, 2)["labels"]
    todo = L.needs_third(p1, p2)
    frame = {s["tension_id"]: s for s in _jsonl(lo(a.run) / "frame-packs.jsonl")}
    win = _rj(lo(a.run) / "frame-windows.json")
    if not todo:
        _wj(pass_dir(a.run, 3) / "labels.json", {"labels": {}, "canary_labels": {}})
        return {"pass": 3, "items": 0, "note": "no split — no third pass"}
    rnd = int(_rj(pass_dir(a.run, 1) / "round.json")["round"])
    salt, seed = salt_seed(rnd, 3)
    batches, keymap = LP.build_batches(
        [frame[t] for t in todo], [], win, salt=salt, seed=seed, batch_size=BATCH_SIZE
    )
    return _write_pass(a.run, 3, batches, keymap, rnd)


# ---------------------------------------------------------------------------------------------- owner (D-g)
def gold(run: Path) -> dict[str, str]:
    p1, p2 = _labels(run, 1)["labels"], _labels(run, 2)["labels"]
    p3f = pass_dir(run, 3) / "labels.json"
    p3 = _rj(p3f)["labels"] if p3f.is_file() else None
    return L.combine(p1, p2, p3)


def cmd_owner_packet(a) -> dict:
    g = gold(a.run)
    gi = sorted(t for t, v in g.items() if v == "g")
    frame = {s["tension_id"]: s for s in _jsonl(lo(a.run) / "frame-packs.jsonl")}
    win = _rj(lo(a.run) / "frame-windows.json")
    items = [LP.labeller_item(frame[t], win, f"l0|{L0_SEED}|owner") for t in gi]
    LP.assert_blind([("owner", items)])
    s = _wj(lo(a.run) / "owner/packet.json", items)
    _wj(
        lo(a.run) / "owner/keymap.json", {it["item_id"]: t for it, t in zip(items, gi, strict=True)}
    )
    # ``fable_g_items``: historical key name — the rater is Opus since R-133-2.
    return {"fable_g_items": len(gi), "packet_sha256": s}


def cmd_owner_confirm(a) -> dict:  # pragma: no cover — interactive; no DB, no transaction (rule 28)
    items = _rj(lo(a.run) / "owner/packet.json")
    out = lo(a.run) / "owner/confirm.json"
    done = _rj(out) if out.is_file() else {}
    for i, it in enumerate(items, 1):
        if it["item_id"] in done:
            continue
        print(
            f"\n=== item {i} of {len(items)} — can both statements be true of the same subject under the same conditions?"
        )
        for side in ("claim_a", "claim_b"):
            p = it[side]
            print(
                f"--- {side}: {p['entity_name']} / {p['attribute']} = {p['value_raw']} ({p['language']})"
            )
            print(f"    quote: {p['quote']}")
            print(f"    context: {p['context']}")
        while True:
            k = (
                input("genuine conflict? [y = yes, a genuine conflict / n = no / q = quit] ")
                .strip()
                .lower()
            )
            if k in ("y", "n", "q"):
                break
        if k == "q":
            break
        done[it["item_id"]] = k == "y"
        _wj(out, done)
    else:
        # Lane L0Z (session 133): the sitting reached the END of the packet — record it as held even when no item was
        # asked. A ZERO-item packet (the real round-1 D-g outcome) otherwise wrote no confirm.json and ``score`` read
        # owner=None -> AWAITING OWNER forever. A q-quit leaves this branch untaken: no write, the sitting stays
        # resumable and not held. No DB and no transaction anywhere in the sitting (rule 28).
        _wj(out, done)
    return {"confirmed_items": len(done), "of": len(items)}


# ---------------------------------------------------------------------------------------------- the verdict
def verdict(  # noqa: PLR0913
    g_gold: Mapping[str, str],
    p1_canary: Mapping[str, str],
    p2_canary: Mapping[str, str],
    canary_truth: Mapping[str, str],
    owner: Mapping[str, bool] | None,
    *,
    k: int,
    n_frame: int,
    l0_rule,
) -> dict[str, Any]:
    """The L0 verdict per PLAN §2 / C0. ``canary_truth`` = ``{tension_id: genuine|spurious}`` for the REAL canaries;
    ``owner`` = ``{tension_id: confirmed?}`` over the rater-g items (None = the sitting has not been held)."""
    n = len(g_gold)
    u = sum(1 for v in g_gold.values() if v == "u")
    real_g = [t for t, v in canary_truth.items() if v == "genuine"]
    if not real_g:
        raise L0Refused(
            "no real known-genuine canary: the C0 void arm is unreachable — plant an owner-confirmed one"
            " (or the owner rules the round runs on the u-share disjunct alone; ORDER P3)"
        )
    both_s = sum(1 for t in real_g if p1_canary.get(t) == "s" and p2_canary.get(t) == "s")
    cls = {
        f"pass{i}": dict(sorted(Counter(pc.get(t, "-") for t in real_g).items()))
        for i, pc in ((1, p1_canary), (2, p2_canary))
    }
    # ``fable_g``: historical name (persisted key) — the RATER's g items; the rater is Opus since R-133-2.
    fable_g = sorted(t for t, v in g_gold.items() if v == "g")
    out: dict[str, Any] = {
        "k": k,
        "items": n,
        "u": u,
        "u_share": round(u / n, 4) if n else None,
        "n_judged": n - u,
        "fable_g": len(fable_g),
        "real_genuine_canaries": len(real_g),
        "real_genuine_called_s_by_both": both_s,
        "real_genuine_canary_label_classes": cls,
    }
    if n != L0_N:
        raise L0Refused(f"{n} items labelled, the L0 draw is {L0_N}")
    if both_s or (u / n) > U_MAX:
        out["verdict"] = "NO READING"
        out["why"] = (
            "void: real known-genuine canary s in both passes"
            if both_s
            else f"void: u share > {U_MAX}"
        )
        return out
    if owner is None or set(owner) != set(fable_g):
        out["verdict"] = "AWAITING OWNER"
        out["why"] = (
            f"D-g: {len(fable_g)} rater-g item(s) need owner confirmation before the count is read"
        )
        return out
    g = sum(1 for t in fable_g if owner[t])
    out["g"] = g
    v, proj = l0_rule(g, n - u, n_frame, k)
    out["projection"] = round(proj, 2)
    out["verdict"] = v
    return out


def cmd_score(a) -> dict:
    m = c6()
    k, n_frame = m.k_from_c5(), m.frame_n()
    g = gold(a.run)
    c1, c2 = _labels(a.run, 1)["canary_labels"], _labels(a.run, 2)["canary_labels"]
    truth_f = lo(a.run) / "canary-truth.json"
    if truth_f.is_file():
        truth, prov = _rj(truth_f), False
    else:
        truth = {
            r["tension_id"]: r["label"]
            for r in _jsonl(lo(a.run) / "canaries.jsonl")
            if r["kind"].startswith("canary_")
        }
        prov = True
    ownf = lo(a.run) / "owner/confirm.json"
    owner = None
    if ownf.is_file():
        km_ = _rj(lo(a.run) / "owner/keymap.json")
        owner = {km_[i]: bool(v) for i, v in _rj(ownf).items()}
    res = verdict(g, c1, c2, truth, owner, k=k, n_frame=n_frame, l0_rule=m.l0)
    res["canary_truth"] = "PROVISIONAL (stage-1 Fable-unanimous)" if prov else "owner-confirmed"
    floor = {
        r["tension_id"]: r["label"]
        for r in _jsonl(lo(a.run) / "canaries.jsonl")
        if r["kind"].startswith("floor_")
    }
    res["floor_reading"] = L.canary_reading(
        [c1, c2], {t: ("g" if v == "genuine" else "s") for t, v in floor.items()}
    )
    _wj(a.run / "score.json", res)
    print(
        f"L0-VERDICT {res['verdict']} k={k} n_judged={res['n_judged']} g={res.get('g', '-')} "
        f"fable_g={res['fable_g']} u_share={res['u_share']} real_genuine_canaries={res['real_genuine_canaries']}"
        f" real_genuine_called_s_by_both={res['real_genuine_called_s_by_both']}"
        f" canary_label_classes={json.dumps(res['real_genuine_canary_label_classes'], sort_keys=True)}"
    )
    return res


# ---------------------------------------------------------------------------------------------- the Opus pilot
def pilot_salt_seed(rnd: int, n: int | str) -> tuple[str, int]:
    """The pilot's salt + seed per pass: distinct from every round salt / seed (``salt_seed``), fresh per pass and per
    pilot round, so the pilot's item ids and batch compositions never repeat across passes."""
    if not 1 <= rnd <= PILOT_MAX_ROUND:
        raise L0Refused(
            f"pilot round {rnd}: the pilot permits round 1 and ONE re-label (round 2) only"
        )
    return f"l0p|{L0_SEED}|pilot-round-{rnd}|pass-{n}", L0_SEED + 1000 + 10 * rnd + int(n)


def cmd_pilot_pack(a) -> dict:
    _pin(RUBRIC, RUBRIC_SHA256, "the labeller rubric")
    require_pilot(a.run, "pilot-pack")
    if a.pass_no not in (1, 2):
        raise L0Refused("the pilot has two passes (1, 2)")
    salt, seed = pilot_salt_seed(a.round, a.pass_no)
    rows = _jsonl(lo(a.run) / "canaries.jsonl")
    win = _rj(lo(a.run) / "canary-windows.json")
    # every pilot row IS an item: build_batches keeps each row's kind in the keymap, so ingest files them all under
    # canary_labels; three batches of <= PILOT_BATCH_SIZE
    batches, keymap = LP.build_batches(
        rows, [], win, salt=salt, seed=seed, batch_size=PILOT_BATCH_SIZE
    )
    res = _write_pass(a.run, a.pass_no, batches, keymap, a.round)
    res["pilot_rule"] = PILOT_RULE_ID
    return res


def _expected_of(row: Mapping[str, Any]) -> str:
    note = str(row.get("ttype_note") or "")
    return note.split("expected=", 1)[1].split(" ", 1)[0] if "expected=" in note else "-"


def pilot_verdict(  # noqa: PLR0913
    p1: Mapping[str, str],
    p2: Mapping[str, str],
    rows: Sequence[Mapping[str, Any]],
    canary_truth: Mapping[str, str] | None,
    *,
    m: int,
    k: int,
    n_frame: int,
    l0_rule,
) -> dict[str, Any]:
    """The registered pilot decision (``PILOT_RULE_ID``, plan Rev 4.3). ``p1`` / ``p2`` = ``{tension_id: g|s|u}`` over
    the SAME pilot rows (two blind passes); ``rows`` = the planted rows (``kind``; floor rows carry ``rule_arm`` and
    ``ttype_note``); ``canary_truth`` = the controller's owner-confirmed ``canary-truth.json`` (None = the stage-1
    labels, whose one genuine canary R-133-1 confirmed). NO READING iff u share over all judgments > PILOT_U_MAX;
    else PROCEED iff every real genuine canary is ``g`` in BOTH passes AND genuine-side misses (any label but ``g`` on a
    genuine-kind row, canary or floor rule-g, both passes, counted fully) <= m; else STOP. Counts only — no id leaves."""
    ids = {str(r["tension_id"]) for r in rows}
    if set(p1) != ids or set(p2) != ids:
        raise L0Refused(
            "the two pilot passes labelled different item sets (or not the planted rows)"
        )
    kind = {str(r["tension_id"]): str(r["kind"]) for r in rows}
    real_g = sorted(t for t, kd in kind.items() if kd == "canary_genuine")
    if not real_g:
        raise L0Refused(
            "no real known-genuine canary among the pilot rows: the canary arm is unreachable"
        )
    if canary_truth is not None:
        tg = sorted(t for t, v in canary_truth.items() if v == "genuine")
        if tg != real_g:
            raise L0Refused("canary-truth.json disagrees with the planted genuine canary set")
    passes = (p1, p2)
    judgments = 2 * len(ids)
    u = sum(1 for pc in passes for v in pc.values() if v == "u")
    gen = [t for t, kd in kind.items() if kd in L.GENUINE_KINDS]
    misses = sum(1 for pc in passes for t in gen if pc[t] != "g")
    canary_ok = all(pc[t] == "g" for pc in passes for t in real_g)
    cls = {
        f"pass{i}": dict(sorted(Counter(pc[t] for t in real_g).items()))
        for i, pc in enumerate(passes, 1)
    }
    # C4 RERUN + C1 IRRELEVANT-PAIRS: each pass's whole label set through the registered L0 rule
    per_pass = []
    for pc in passes:
        g = sum(1 for v in pc.values() if v == "g")
        nj = sum(1 for v in pc.values() if v != "u")
        v, proj = l0_rule(g, nj, n_frame, k) if nj else ("FAIL (LAND)", 0.0)
        per_pass.append(
            {"g": g, "u": len(pc) - nj, "n_judged": nj, "projection": round(proj, 2), "verdict": v}
        )
    flips = Counter(f"{p1[t]}->{p2[t]}" for t in sorted(ids) if p1[t] != p2[t])
    rerun = {
        "items": len(ids),
        "agree": len(ids) - sum(flips.values()),
        "kappa": None if (kp := L.kappa(p1, p2)) is None else round(kp, 4),
        "flips": dict(sorted(flips.items())),
        "same_landing": per_pass[0]["verdict"] == per_pass[1]["verdict"],
    }
    # C1 ATTRIBUTION: rater vs planted truth (rule label for the floor, stage-1 / owner label for the real canaries)
    att = {}
    for i, pc in enumerate(passes, 1):
        c: dict[str, Counter] = {}
        for r in rows:
            t = str(r["tension_id"])
            want = "g" if kind[t] in L.GENUINE_KINDS else "s"
            if pc[t] != want:
                key = f"{kind[t]}|{r.get('rule_arm') or '-'}|{_expected_of(r)}"
                c.setdefault(key, Counter())[f"{want}->{pc[t]}"] += 1
        att[f"pass{i}"] = {kk: dict(sorted(v.items())) for kk, v in sorted(c.items())}
    # C3 KNOWN-GOOD on Opus labels: the WHOLE L0 rule on the pass-1 floor labels (the c6 L0-C3-KNOWN-GOOD analog)
    floor = [t for t, kd in kind.items() if kd.startswith("floor_")]
    fg = sum(1 for t in floor if p1[t] == "g")
    fn = sum(1 for t in floor if p1[t] != "u")
    kv, kproj = l0_rule(fg, fn, n_frame, k) if fn else ("FAIL (LAND)", 0.0)
    out: dict[str, Any] = {
        "rule": PILOT_RULE_ID,
        "m": m,
        "items": len(ids),
        "judgments": judgments,
        "u": u,
        "u_share": round(u / judgments, 4),
        "genuine_side_judgments": 2 * len(gen),
        "genuine_side_misses": misses,
        "real_genuine_canaries": len(real_g),
        "real_genuine_g_both": canary_ok,
        "real_genuine_canary_label_classes": cls,
        "canary_truth": "stage-1 labels (genuine canary owner-confirmed, R-133-1)"
        if canary_truth is None
        else "owner-confirmed",
        "per_pass": per_pass,
        "rerun": rerun,
        "attribution": att,
        "known_good": {
            "floor_g": fg,
            "floor_n_judged": fn,
            "projection": round(kproj, 2),
            "verdict": kv,
        },
    }
    if u / judgments > PILOT_U_MAX:
        out["verdict"], out["why"] = "NO READING", f"u share > {PILOT_U_MAX}"
    elif canary_ok and misses <= m:
        out["verdict"], out["why"] = "PROCEED", f"genuine canary g in both passes and misses <= {m}"
    else:
        out["verdict"] = "STOP"
        out["why"] = (
            "a real genuine canary not g in both passes"
            if not canary_ok
            else f"genuine-side misses > {m}"
        )
    return out


def pilot_p_proceed(e_fn: float, m: int, *, n_floor_g: int = 11, n_canary_g: int = 1) -> float:
    """P(PROCEED) under independent per-judgment rater miss rate ``e_fn`` and no u (the pilot rule's arithmetic): every
    genuine canary judgment a hit, and <= m misses among the 2 x ``n_floor_g`` floor rule-g judgments."""
    from math import comb

    n = 2 * n_floor_g
    cdf = sum(comb(n, i) * e_fn**i * (1 - e_fn) ** (n - i) for i in range(min(m, n) + 1))
    return (1 - e_fn) ** (2 * n_canary_g) * cdf


def cmd_pilot_score(a) -> dict:
    require_pilot(a.run, "pilot-score")
    mod = c6()
    k, n_frame = mod.k_from_c5(), mod.frame_n()
    rows = _jsonl(lo(a.run) / "canaries.jsonl")
    c1, c2 = _labels(a.run, 1)["canary_labels"], _labels(a.run, 2)["canary_labels"]
    tf = lo(a.run) / "canary-truth.json"
    truth = _rj(tf) if tf.is_file() else None
    res = pilot_verdict(c1, c2, rows, truth, m=PILOT_M, k=k, n_frame=n_frame, l0_rule=mod.l0)
    _wj(a.run / "pilot-score.json", res)
    pp, rr, kg = res["per_pass"], res["rerun"], res["known_good"]
    print(
        f"L0P-VERDICT {res['verdict']} rule={PILOT_RULE_ID} m={PILOT_M} genuine_side_misses="
        f"{res['genuine_side_misses']} of {res['genuine_side_judgments']} real_genuine_g_both={res['real_genuine_g_both']}"
        f" u_share={res['u_share']} canary_label_classes={json.dumps(res['real_genuine_canary_label_classes'], sort_keys=True)}"
    )
    print(
        f"L0P-C4-RERUN pass 1 -> {pp[0]['verdict']}; pass 2 -> {pp[1]['verdict']}; two executed Opus labelling runs give"
        f" one landing: {rr['same_landing']}"
    )
    print(
        f"L0P-C4-RERUN-AGREEMENT items {rr['items']} agree {rr['agree']} kappa {rr['kappa']} flips"
        f" {json.dumps(rr['flips'], sort_keys=True)}"
    )
    print(
        f"L0P-C1-IRRELEVANT-PAIRS the same {res['items']} rows twice blind (fresh salt / seed / batches): g"
        f" {pp[0]['g']}/{pp[1]['g']}, u {pp[0]['u']}/{pp[1]['u']}; projections {pp[0]['projection']} /"
        f" {pp[1]['projection']}; same landing {rr['same_landing']}"
    )
    for i in (1, 2):
        print(
            f"L0P-C1-ATTRIBUTION pass {i}: rater vs planted truth by (kind|arm|expected):"
            f" {json.dumps(res['attribution'][f'pass{i}'], sort_keys=True)}"
        )
    print(
        f"L0P-C3-KNOWN-GOOD real conflict-rich floor, Opus pass 1 g {kg['floor_g']} of {kg['floor_n_judged']}:"
        f" projection {round(kg['projection'])} -> {kg['verdict']}"
    )
    return res


# ---------------------------------------------------------------------------------------------- the agent file
def frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        raise ValueError("no frontmatter")
    head = text[4 : text.index("\n---\n", 4)]
    out = {}
    for line in head.splitlines():
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip()
    return out


def agent_problems(installed: Path, template: Path = AGENT_TEMPLATE) -> list[str]:
    if not installed.is_file():
        return [f"not installed at {installed}"]
    t = installed.read_text(encoding="utf-8")
    try:
        fm = frontmatter(t)
    except ValueError as e:
        return [str(e)]
    p = []
    if set(fm) != {"name", "description", "tools", "model"}:
        p.append(f"frontmatter keys {sorted(fm)}")
    if fm.get("name") != AGENT_NAME:
        p.append(f"name is not {AGENT_NAME}")
    tools = frozenset(x.strip() for x in fm.get("tools", "").split(",") if x.strip())
    if tools != AGENT_TOOLS:
        p.append(f"tools {sorted(tools)} != {sorted(AGENT_TOOLS)}")
    if fm.get("model") != AGENT_MODEL:
        p.append(f"model {fm.get('model')!r} != {AGENT_MODEL!r}")
    if installed.read_bytes() != template.read_bytes():
        p.append("installed copy is not byte-equal to the committed template")
    return p


def cmd_check_agent(a) -> dict:
    p = agent_problems(a.installed)
    return {"installed": str(a.installed), "template_sha256": sha(AGENT_TEMPLATE), "problems": p}


# ---------------------------------------------------------------------------------------------- rehearsal stub
def stub_labels(
    keymap: Mapping[str, Mapping[str, str]], truth: Mapping[str, str], mode: str, n: int | str
) -> dict[str, str]:
    """REHEARSAL ONLY. ``truth`` = ``{tension_id: g|s}`` for synthetic items; canaries answer their own kind. Modes:
    ``exact`` (the truth), ``void`` (exact, but every real known-genuine canary called ``s``), ``unsure`` (exact, but
    the same ~15 % of the items ``u`` in EVERY pass, so the third pass cannot resolve them), ``split`` (pass 2 flips one genuine item to ``s`` — exercises the third pass)."""
    out = {}
    for iid, k in sorted(keymap.items()):
        kind, t = k["kind"], k["tension_id"]
        if kind in L.GENUINE_KINDS:
            lab = "s" if (mode == "void" and kind == "canary_genuine") else "g"
        elif kind in L.SPURIOUS_KINDS:
            lab = "s"
        else:
            lab = truth.get(t, "s")
            if mode == "unsure" and random.Random(f"stub|unsure|{t}").random() < 0.15:
                lab = "u"
        out[iid] = lab
    if mode.startswith("pilot-"):
        _pilot_stub(out, keymap, mode, str(n))
    if mode == "split" and str(n) == "2":
        gi = sorted(
            i
            for i, k in keymap.items()
            if k["kind"] == "item" and truth.get(k["tension_id"]) == "g"
        )
        if gi:
            out[gi[0]] = "s"
    return out


def _pilot_stub(
    out: dict[str, str], keymap: Mapping[str, Mapping[str, str]], mode: str, n: str
) -> None:
    """REHEARSAL ONLY — the pilot's known-worse / boundary raters on top of ``exact``: ``pilot-canary-1pass`` (the real
    genuine canary ``s`` in pass 1 only), ``pilot-miss-3`` / ``pilot-miss-4`` (2 + 1 / 2 + 2 floor rule-g rows ``s``),
    ``pilot-u`` (17 floor rule-s rows ``u`` in both passes: 34 of 166 > 10 %)."""
    by: dict[str, list[str]] = {}
    for iid, k in sorted(keymap.items(), key=lambda x: x[1]["tension_id"]):
        by.setdefault(k["kind"], []).append(iid)
    if mode == "pilot-canary-1pass" and n == "1":
        for iid in by.get("canary_genuine", []):
            out[iid] = "s"
    elif mode in ("pilot-miss-3", "pilot-miss-4"):
        per = {"1": 2, "2": 1 if mode == "pilot-miss-3" else 2}.get(n, 0)
        fg = by.get("floor_genuine", [])
        for iid in fg[:per] if n == "1" else fg[::-1][:per]:
            out[iid] = "s"
    elif mode == "pilot-u":
        for iid in by.get("floor_spurious", [])[:17]:
            out[iid] = "u"


def _synth_pole(tid: str, side: str, lang: str) -> dict[str, Any]:
    return {
        "claim_id": f"{tid}-{side}",
        "entity_name": f"synthetic entity {tid}",
        "attribute": "synthetic attribute",
        "value_raw": side,
        "value_norm": None,
        "modality": "observation",
        "polarity": "affirms",
        "scope": {},
        "language": lang,
        "quote": f"synthetic quote {tid} {side}",
        "doc_id": f"synthetic-doc-{tid}-{side}",
        "source_type": "synthetic",
    }


def synthetic_frame(
    cells: Mapping[str, int], *, genuine: int, seed: int
) -> tuple[list[dict], dict[str, str]]:
    """REHEARSAL ONLY: a synthetic frame with the census's per-cell counts (no corpus text) and a truth map with
    exactly ``genuine`` genuine conflicts placed uniformly."""
    frame = []
    for c, n in sorted(cells.items()):
        tt, ps = c.split("/")
        lang = "ru" if ps == "cyrillic" else "en"
        for i in range(n):
            tid = f"synth-{tt}-{ps}-{i:05d}"
            frame.append(
                {
                    "tension_id": tid,
                    "ttype": tt,
                    "pair_script": ps,
                    "same_document": i % 2 == 0,
                    "pole_claims": [f"{tid}-a", f"{tid}-b"],
                    "poles": [_synth_pole(tid, "a", lang), _synth_pole(tid, "b", lang)],
                    "engine_rationale": "",
                }
            )
    ids = sorted(f["tension_id"] for f in frame)
    gset = set(random.Random(f"{seed}|synth-truth").sample(ids, genuine))
    return frame, {t: ("g" if t in gset else "s") for t in ids}


def cmd_synth(a) -> dict:
    require_rehearsal(a.run, "synth")
    frame, truth = synthetic_frame(census_cells(), genuine=a.genuine, seed=a.seed)
    fp = lo(a.run) / "frame-packs.jsonl"
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text("".join(json.dumps(s) + "\n" for s in frame), encoding="utf-8")
    _wj(lo(a.run) / "frame-windows.json", {})
    _wj(lo(a.run) / "truth.json", truth)
    # one synthetic REAL known-genuine canary + two spurious (the stage-1 shape: 1 genuine / 16 spurious)
    cans = []
    for i, lab in enumerate(("genuine", "spurious", "spurious")):
        tid = f"synth-canary-{i}"
        cans.append(
            {
                "tension_id": tid,
                "ttype": "hard",
                "pair_script": "latin",
                "same_document": False,
                "pole_claims": [f"{tid}-a", f"{tid}-b"],
                "poles": [_synth_pole(tid, "a", "en"), _synth_pole(tid, "b", "en")],
                "engine_rationale": "",
                "label": lab,
                "kind": f"canary_{lab}",
            }
        )
    cp = lo(a.run) / "synthetic-real-canaries.jsonl"
    cp.write_text("".join(json.dumps(c) + "\n" for c in cans), encoding="utf-8")
    _wj(lo(a.run) / "synthetic-real-windows.json", {})
    return {"frame": len(frame), "genuine": a.genuine, "synthetic_real_canaries": len(cans)}


def cmd_stub_owner(a) -> dict:
    require_rehearsal(a.run, "stub-owner")
    km_ = _rj(lo(a.run) / "owner/keymap.json")
    _wj(lo(a.run) / "owner/confirm.json", {i: a.confirm == "all" for i in km_})
    return {"stub_owner": a.confirm, "items": len(km_)}


def cmd_stub_rate(a) -> dict:
    require_rehearsal(a.run, "stub-rate")
    d = pass_dir(a.run, a.pass_no)
    keymap, sent = _rj(d / "keymap.json"), _rj(d / "sent.json")
    labs = stub_labels(keymap, _rj(a.truth), a.mode, a.pass_no)
    written = {}
    for b, ids in sent.items():
        written[b] = _wj(d / "out" / f"{b}.json", [{"item_id": i, "label": labs[i]} for i in ids])
    # the stub's confinement record (REHEARSAL: a stub writes no transcript; the audit step is exercised separately)
    _wj(
        a.run / f"audit-pass-{a.pass_no}.json",
        {
            "pass": a.pass_no,
            "batches": len(sent),
            "clean": len(sent),
            "quarantine": [],
            "no_transcript": [],
            "classes": {},
            "written_sha256": dict(sorted(written.items())),
            "stub": True,
        },
    )
    return {"pass": a.pass_no, "mode": a.mode, "batches": len(sent)}


# ---------------------------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="OI-380 L0 run kit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *, run=True, pn=False):
        p = sub.add_parser(name)
        if run:
            p.add_argument("--run", type=Path, required=True)
            p.add_argument(
                "--record", type=Path, help="the TRACKED counts-only record dir (l0/record/round-R)"
            )
        if pn:
            p.add_argument("--pass", dest="pass_no", type=int, required=True)
        p.set_defaults(fn=fn)
        return p

    p = add("frame", cmd_frame)
    p.add_argument("--expect-db", required=True)
    p.add_argument("--pad", type=int, default=400)
    add("draw", cmd_draw)
    p = add("canaries", cmd_canaries)
    p.add_argument(
        "--real-canaries", type=Path, help="REHEARSAL: synthetic real canaries (unpinned)"
    )
    p.add_argument("--real-windows", type=Path)
    add("pack", cmd_pack, pn=True).add_argument("--round", type=int, default=1)
    p = add("supersede", cmd_supersede, pn=True)
    p.add_argument("--batch", required=True)
    p.add_argument("--transcript", type=Path, required=True)
    add("check-wave", cmd_check_wave, pn=True)
    add("audit", cmd_audit, pn=True).add_argument(
        "--transcripts", type=Path, action="append", required=True
    )
    add("ingest", cmd_ingest, pn=True)
    add("pack-third", cmd_pack_third)
    add("owner-packet", cmd_owner_packet)
    add("owner-confirm", cmd_owner_confirm)
    add("score", cmd_score)
    add("pilot-pack", cmd_pilot_pack, pn=True).add_argument("--round", type=int, default=1)
    add("pilot-score", cmd_pilot_score)
    add("check-agent", cmd_check_agent, run=False).add_argument(
        "--installed", type=Path, required=True
    )
    p = add("stub-rate", cmd_stub_rate, pn=True)
    p.add_argument("--truth", type=Path, required=True)
    p.add_argument(
        "--mode",
        choices=(
            "exact",
            "void",
            "unsure",
            "split",
            "pilot-canary-1pass",
            "pilot-miss-3",
            "pilot-miss-4",
            "pilot-u",
        ),
        required=True,
    )
    p = add("synth", cmd_synth)
    p.add_argument("--genuine", type=int, required=True)
    p.add_argument("--seed", type=int, default=7)
    add("stub-owner", cmd_stub_owner).add_argument(
        "--confirm", choices=("all", "none"), required=True
    )
    a = ap.parse_args(argv)
    name = f"{a.cmd}{'-pass-' + str(a.pass_no) if hasattr(a, 'pass_no') else ''}.json"
    rec = getattr(a, "record", None)
    once = rec is not None and a.cmd in RECORDED and a.cmd != "supersede"
    # Fable kit r3 MINOR-1: a FINAL record makes ANY later run a re-run — refused BEFORE the command runs (nothing in the
    # run root moves, no verdict line prints); the final-outcome gate below decides only whether a run WRITES the record.
    if once and (rec / name).exists():
        print(f"REFUSED {a.cmd}: the record {rec / name} already exists (written once)")
        return 2
    try:
        res = a.fn(a)
    except (L0Refused, L.LabelError, FrameRefused) as e:
        print(f"REFUSED {a.cmd}: {e}")
        return 2
    if getattr(a, "run", None) is not None and a.cmd not in ("score", "pilot-score"):
        _wj(a.run / name, res)
    if rec is not None and a.cmd in RECORDED:
        if a.cmd == "supersede":  # one record row per retirement
            name = f"supersede-pass-{a.pass_no}-{res['superseded_n']}.json"
        if a.cmd in RECORD_ON_FINAL:
            if not final_outcome(a.cmd, res):
                print(
                    f"(no record: {a.cmd} is not final yet — re-run after the recovery / the sitting)",
                    file=sys.stderr,
                )
            elif (rec / name).exists():
                print(
                    f"REFUSED {a.cmd}: the FINAL record {rec / name} already exists (written once)"
                )
                return 2
            else:
                _wj(rec / name, res)
        else:
            _wj(rec / name, res)
    print(json.dumps(res, sort_keys=True, ensure_ascii=False))
    if a.cmd == "check-agent" and res["problems"]:
        return 1
    if a.cmd == "check-wave" and (res["missing"] or res["invalid"]):
        return 1
    if a.cmd == "audit" and (res["quarantine"] or res["no_transcript"]):
        return 1
    if a.cmd == "score" and res["verdict"] == "AWAITING OWNER":
        return 3
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
