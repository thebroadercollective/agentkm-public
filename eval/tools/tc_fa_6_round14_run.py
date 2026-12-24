#!/usr/bin/env python3
"""TC-FA-6 rater round 14 — the run script (lane fa-read; PREREG-TC-FA-6 r11 (r10 + the Opus rater, R-142-242); D-234 m2; D-244).

The round as PREREG r7 registers it, every step a subcommand; text-bearing files only under a ``local-only/`` root:

  tree      check_tree(T, marker sha) -> <root>/tree.json: km.claims.prompt / fact_match / fa_fold resolve to
            T/src/<rel>, T's HEAD is the clone marker's sha with a clean src/ and km.toml, the two src pins hold; the
            record holds T's EXTRACTOR_VERSION and (PREREG r7, B7) T's LIVE extractor version
            (live_extractor_version(<T's km.toml>)), which must equal --expect-live-version (the version of record
            the PREREG registers; else refused). P3 is scored against that live version. Every later step that reads
            labels or scores re-asserts the tree IN PROCESS (assert_in_process_tree, the live version included) —
            run this script with PYTHONPATH=<T>/src.
  draw      the draw of record on the clone, in ONE READ ONLY transaction with statement_timeout: guard_db_name
            before any connection, check_connected after; per cell the Persian sample (the shipped chunk draw),
            THE TRIM against the control's reachable tables, the control kind-matched to the TRIMMED sample, the
            350-at-both-arms unit rule (PREREG r8: the control is drawn by control_draw — tables first, the
            Persian arm's per-document cap of 80 on the document's total — and its reachable tables are what that
            draw accepts at the sample's text quota, reachable_tables; a short control is a recorded not_read); the machine leg (canon from --derived, no default); every claim of the
            sampled chunks; the census (claims labelled fa, non-superseded, by source type) and F9 (documents on
            neither registered list); the identity record (database, migrations, manifest sha, the marker sha as
            the git sha, extractor_versions over every drawn claim, the tree record); the lane pool (both arms of
            every cell, ONE shuffle, the pass-1 input fields only).
  render    a wave's inputs (fields whitelisted per pass), prompts and manifest (agent tcfa6-spot-rater-fable,
            rubric_path pinned) — refused before check_installed_agent passes and when any file exists.
  union     after L1A and L1B are read through read_wave: the pinned union with its UNDECIDED marks -> pass1/
            union.jsonl, the counts, and the step-6 note (WITHOUT_MARKED_NOTE).
  pass2 / pass3   the pass-2 input (one line per chunk: chunk_id, text, labels[] of LABEL_FIELDS, rows shuffled by
            the pass-2 seed) and the pass-3 input (one line per chunk: the pass-2 additions).
  relabel   the re-label slice: one pass-1 shard chosen by seed, labelled again by FRESH lanes (waves R1A / R1B).
  canary    the G-4 full-size canary shard (tc_fa_6_round4.build_canary): waves C1A / C1B / C2 / C3, one shard each.
  redispatch  ONE shard of a multi-shard wave: its output moved aside, a one-shard re-dispatch manifest <wave>-RD<n>
            (same paths), recorded in passes/<wave>.redispatch.json; read_wave then takes that shard's bytes from the
            re-dispatch pass's audit.
r11 (R-142-242, D-443): every pass marked at or after R11_CUTOFF names the Opus rater (tcfa6-spot-rater-opus); a pass
marked before it names the Fable rater it was rendered with (the cut is read from the pass's own mark). A shard of a
pre-r11 wave that has no valid Fable output goes through ``redispatch`` (Opus) or the r11 split (tc_fa_6_round14_r11.py,
outside this script, D-441); read_wave reads a split shard as its two audited halves in order. Every pass read needs
a model record (``model-audit``: every transcript of a covered shard ran the model its agent type pins). The pre-r11
L2 wave's Fable-read shards must be exactly the frozen list R11-L2-FABLE-SHARDS.txt (pinned below).
read_wave reads a wave's outputs ONLY when every shard is covered by a clean audit whose outputs keys equal the
manifest's shard ids (non-empty), whose mark names exactly this wave and the manifest's paths, rubric and agent per
shard, and whose recorded sha256 equals the sha256 of the bytes read — each output read ONCE, hashed, then parsed.
Scoring itself is the pinned scorer's (eval/tools/tc_fa_6_score.py, r3-fold1 step 6 layout); before it runs,
``guard_scoring`` re-asserts the tree in process. No model, no network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]
for _p in (_REPO, _REPO / "eval" / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import tc_fa_6_round4 as R4  # noqa: E402
import tc_fa_6_score as T  # noqa: E402
from scripts.fa.gold import round_audit as RA  # noqa: E402

CLONE_DB = "km_clone_ing2"
AGENT = R4.AGENT  # tcfa6-spot-rater-fable: every pass marked before R11_CUTOFF (R-142-187)
AGENT_SHA256 = "3bed6017bb0d161cadeffd88742cdbf11fabc258c7f45fa00c8b79307894e62d"
#: r11 (R-142-242): the Opus 5.5 fork of the Fable rater (body unchanged except the model and the round named).
AGENT_OPUS = "tcfa6-spot-rater-opus"
AGENT_OPUS_SHA256 = "3de96f9d5809815b6fbf349b14277185206570c610196da31686a8c0915bc400"
RATER_PINS = {AGENT: AGENT_SHA256, AGENT_OPUS: AGENT_OPUS_SHA256}
RATER_MODEL = {AGENT: "claude-fable-5-2", AGENT_OPUS: "claude-opus-5-5"}
#: r11: a pass marked at or after this instant names AGENT_OPUS; before it, AGENT (the last Fable mark of round 14,
#: R2, is 2026-11-21T12:45:15Z; the host reboot that preceded r11 is 15:26Z; no r11 pass is marked before 15:30Z).
R11_CUTOFF = "2026-11-21T15:30:00+00:00"
#: r11: the pre-r11 L2 wave's shards read from Fable outputs (p20 'valid': output present, every label echoed, no
#: orphan or bad verdict word, every transcript claude-fable-5-2, audit clean) — frozen, sha-pinned.
R11_FABLE_L2_LIST = (
    Path(__file__).resolve().parents[1]
    / "packs"
    / "spot-check"
    / "tc-fa-6"
    / "R11-L2-FABLE-SHARDS.txt"
)
R11_FABLE_L2_SHA256 = "96fe499d08c4fb8a4be07d6721fffe7445903dff56199f703cd971bcd7f9bdb2"
DRAW_SEED = "tc-fa-6-r1"
SEED_LANE_B = "tc-fa-6-r2|pass1b"
SEED_PASS2 = "tc-fa-6-r2|pass2"
SEED_RELABEL = "tc-fa-6-r2|relabel"
SEED_CANARY = "tc-fa-6-r2|canary"
K = 400
CAP_SHARE = 0.20
DECISIVE_N = 350
SHARD_MAX_CHUNKS = 30
SHARD_MAX_CHARS = 45_000
TRIM_MAX_SHARE = 0.05
CELLS = ("html", "paper", "standard")
SRC_PINS = {
    "src/km/claims/fact_match.py": "1dbaef2b267aa23329606738e3e14e755a9c0ef36e9647d878800196cd392d75",
    "src/km/common/fa_fold.py": "58f47d15df2d4a802949821219f744c81b3fac1f6f3b1b94b715c357f53d1e11",
}
MODULES = {
    "prompt": "km.claims.prompt",
    "fact_match": "km.claims.fact_match",
    "fa_fold": "km.common.fa_fold",
}
MODULE_REL = {
    "prompt": "src/km/claims/prompt.py",
    "fact_match": "src/km/claims/fact_match.py",
    "fa_fold": "src/km/common/fa_fold.py",
}
RUBRIC_DIR = _REPO / "eval" / "packs" / "spot-check" / "tc-fa-6"
#: wave -> prompt pass (tc_fa_6_round4.prompt_text): the round, the re-label slice, the G-4 canary.
WAVE_PASS = {
    "L1A": "1a", "L1B": "1b", "L2": "2", "L3": "3",
    "R1A": "1a", "R1B": "1b", "R2": "2", "R3": "3",
    "C1A": "1a", "C1B": "1b", "C2": "2", "C3": "3",
    "B2": "2",  # r11: the bridge canary (a throwaway root; tc_fa_6_round14_r11.py)
}  # fmt: skip
LABEL_FIELDS = ("chunk_id", "kind", "entity_surface", "attribute", "value_raw", "quote")
#: the input fields each pass's rubric names (D-244 m1: anything else is refused — the blind).
INPUT_FIELDS = {
    "1": ("chunk_id", "title", "source_type", "section_path", "kind", "text"),
    "2": ("chunk_id", "text", "labels"),
    "3": ("chunk_id", "text", "labels"),
}
STEP6_NOTE = R4.WITHOUT_MARKED_NOTE


class RunError(RuntimeError):
    pass


class NotRead(RunError):
    """A type is not read under this revision (the trim beyond 5 %)."""


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _require_local_only(root: Path) -> Path:
    if "local-only" not in Path(root).resolve().parts:
        raise RunError(f"{root}: text-bearing outputs must live under a local-only/ directory")
    return Path(root)


def _wj(path: Path, rows: Sequence[Mapping]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(dict(r), ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def _rj(path: Path) -> list[dict]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


# --------------------------------------------------------------------------------------------- the store guard


def guard_db_name(expect_db: str) -> str:
    """Refuses before any connection unless the database named is the registered clone."""
    if expect_db != CLONE_DB:
        raise RunError(
            f"--expect-db {expect_db!r}: round 14 reads only {CLONE_DB} (never km, km_test or a twin)"
        )
    return expect_db


def check_connected(current_database: str) -> None:
    if current_database != CLONE_DB:
        raise RunError(f"connected to {current_database!r}, not {CLONE_DB}")


# --------------------------------------------------------------------------------------------- the tree T


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(tree), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def check_tree(tree: Path, marker_sha: str, *, python: str = sys.executable) -> dict[str, Any]:
    """The tree T the pinned scorer imports (r6 section 1). Returns the identity-file record; refuses otherwise.

    PREREG r7 (B7, D-394): the record also holds T's LIVE extractor version — ``live_extractor_version(<T's km.toml>)``
    with the toml passed explicitly, the R-3 key the claims of a clone written by T carry (extraction Version 2: the
    mode's stamp; mode off: EXTRACTOR_VERSION) — and the sha256 of T's km.toml it was resolved from. A tree whose
    prompt module predates the function resolves to EXTRACTOR_VERSION (exactly the function's own mode-off answer).
    P3 keys on it (score); the clone toml differs from T's km.toml only in path keys (clone_pair.check_toml)."""
    tree = tree.resolve()
    head = _git(tree, "rev-parse", "HEAD")
    if head != marker_sha:
        raise RunError(f"T's HEAD {head[:12]} is not the clone marker's sha {marker_sha[:12]}")
    if _git(tree, "status", "--porcelain", "--", "src", "km.toml"):
        raise RunError("T's src/ or km.toml is not clean")
    for rel, pin in SRC_PINS.items():
        if _sha(tree / rel) != pin:
            raise RunError(f"T's {rel} is not the pinned bytes")
    if not (tree / "km.toml").is_file():
        raise RunError("T has no km.toml (the live extractor version is resolved from it)")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONHOME"}
    env["PYTHONPATH"] = str(tree / "src")
    code = (
        "import json, sys, tomllib, km.claims.prompt as p, km.claims.fact_match as f, km.common.fa_fold as g; "
        "t = tomllib.load(open(sys.argv[1], 'rb')); lv = getattr(p, 'live_extractor_version', None); "
        "print(json.dumps([p.__file__, p.EXTRACTOR_VERSION, f.__file__, g.__file__, "
        "lv(t) if lv is not None else p.EXTRACTOR_VERSION]))"
    )
    out = subprocess.run(
        [python, "-c", code, str(tree / "km.toml")],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tree / "src"),
    ).stdout
    prompt_file, version, fm_file, ff_file, live = json.loads(out.strip().splitlines()[-1])
    resolved = {"prompt": prompt_file, "fact_match": fm_file, "fa_fold": ff_file}
    for key, f in resolved.items():
        if Path(f).resolve() != (tree / MODULE_REL[key]).resolve():
            raise RunError(f"{MODULES[key]} resolves to {f}, not {tree / MODULE_REL[key]}")
    if not isinstance(live, str) or not live:
        raise RunError("T's live extractor version did not resolve to a non-empty string")
    return {
        "tree": str(tree),
        "marker_sha": marker_sha,
        "extractor_version": version,
        "live_extractor_version": live,
        "km_toml_sha256": _sha(tree / "km.toml"),
        "resolved": {k: str(Path(v).resolve()) for k, v in resolved.items()},
    }


def live_version_in_process(rec: Mapping[str, Any], prompt_mod: Any) -> str:
    """T's live extractor version re-resolved by THIS process's prompt module over T's km.toml (its bytes re-checked
    against the tree record), the way check_tree resolved it."""
    import hashlib
    import tomllib

    raw = (
        Path(rec["tree"]) / "km.toml"
    ).read_bytes()  # read ONCE, then hashed and parsed (review m3)
    if hashlib.sha256(raw).hexdigest() != rec["km_toml_sha256"]:
        raise RunError("T's km.toml is not the bytes the tree record was resolved from")
    lv = getattr(prompt_mod, "live_extractor_version", None)
    if lv is None:
        return str(prompt_mod.EXTRACTOR_VERSION)
    return str(lv(tomllib.loads(raw.decode("utf-8"))))


def marker_sha_from_record(record: Path, marker_sha: str) -> str:
    """The clone marker's sha from its committed record (the runbook's L10 marker record): exactly one distinct
    40-hex sha in the file, equal to --marker-sha, else refused."""
    import re

    found = sorted(set(re.findall(r"\b[0-9a-f]{40}\b", Path(record).read_text(encoding="utf-8"))))
    if len(found) != 1:
        raise RunError(f"{record}: want exactly one 40-hex sha, found {len(found)}")
    if found[0] != marker_sha:
        raise RunError(f"{record}: its sha {found[0][:12]} is not the sha {marker_sha[:12]} given")
    return found[0]


def assert_in_process_tree(
    rec: Mapping[str, Any], modules: Mapping[str, Any] | None = None
) -> None:
    """D-244 MAJOR 2: the modules THIS process imported are the ones check_tree recorded under T, with the pinned
    bytes and the recorded EXTRACTOR_VERSION. Called before the union and before any scoring."""
    if modules is None:
        import importlib

        modules = {k: importlib.import_module(m) for k, m in MODULES.items()}
    for key, mod in modules.items():
        f = str(Path(str(getattr(mod, "__file__", ""))).resolve())
        if f != rec["resolved"][key]:
            raise RunError(f"{MODULES[key]} in this process is {f}, not T's {rec['resolved'][key]}")
        if not Path(f).resolve().is_relative_to(Path(rec["tree"]).resolve()):
            raise RunError(f"{MODULES[key]} resolves outside T")
        rel = MODULE_REL[key]
        if rel in SRC_PINS and _sha(Path(f)) != SRC_PINS[rel]:
            raise RunError(f"{MODULES[key]} in this process is not the pinned bytes")
    if getattr(modules["prompt"], "EXTRACTOR_VERSION", None) != rec["extractor_version"]:
        raise RunError(
            "km.claims.prompt.EXTRACTOR_VERSION in this process is not the one recorded for T"
        )
    if "live_extractor_version" not in rec or "km_toml_sha256" not in rec:
        raise RunError(
            "the tree record predates PREREG r7 (no live extractor version): re-run the tree step"
        )
    if live_version_in_process(rec, modules["prompt"]) != rec["live_extractor_version"]:
        raise RunError("the live extractor version in this process is not the one recorded for T")


def _tree(root: Path) -> dict[str, Any]:
    p = root / "tree.json"
    if not p.is_file():
        raise RunError("no tree.json — run the tree step first")
    return json.loads(p.read_text(encoding="utf-8"))


def guard_scoring(root: Path) -> dict[str, Any]:
    rec = _tree(root)
    assert_in_process_tree(rec)
    return rec


# --------------------------------------------------------------------------------------------- shards and order


def lane_order(pool: Sequence[Mapping], lane: str) -> list[Mapping]:
    """Lane A keeps the lane pool's (shuffled) order; lane B is re-ordered by its own seed (r3-fold1 / r6)."""
    if lane == "A":
        return list(pool)
    if lane == "B":
        return list(R4._order(SEED_LANE_B, pool))
    raise RunError(f"lane {lane!r}")


def cut_shards(
    rows: Sequence[Mapping], *, max_chunks: int = SHARD_MAX_CHUNKS, max_chars: int = SHARD_MAX_CHARS
) -> list[list[Mapping]]:
    """Consecutive shards in the given order, each at most ``max_chunks`` chunks and ``max_chars`` characters."""
    shards: list[list[Mapping]] = []
    cur: list[Mapping] = []
    chars = 0
    for i, r in enumerate(rows):
        n = len(str(r["text"]))
        if n > max_chars:
            raise RunError(
                f"row {i} alone holds {n} characters, over {max_chars}"
            )  # m2: no chunk id
        if cur and (len(cur) >= max_chunks or chars + n > max_chars):
            shards.append(cur)
            cur, chars = [], 0
        cur.append(r)
        chars += n
    if cur:
        shards.append(cur)
    return shards


# --------------------------------------------------------------------------------------------- render and guards


def _rubric_copy(root: Path, k: str) -> Path:
    src = RUBRIC_DIR / f"LANE-RUBRIC-pass{k}.md"
    dst = root / "pack" / src.name
    if _sha(src) != R4.RUBRIC_SHA256[k]:
        raise RunError(f"{src}: not the pinned pass-{k} rubric")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        shutil.copyfile(src, dst)
    if _sha(dst) != R4.RUBRIC_SHA256[k]:
        raise RunError(f"{dst}: the copy drifted")
    return dst


def check_input_fields(rows: Sequence[Mapping], k: str) -> None:
    """D-244 m1: a pass's input carries exactly the fields its rubric names; pass-2/3 labels only LABEL_FIELDS."""
    want = set(INPUT_FIELDS[k])
    for i, r in enumerate(rows):
        if set(r) != want:
            raise RunError(
                f"pass-{k} input row {i}: fields {sorted(set(r) ^ want)} differ from the rubric's"
            )
        if k in ("2", "3"):
            for lab in r["labels"]:
                if set(lab) - set(LABEL_FIELDS) - {"added"}:
                    raise RunError(
                        f"pass-{k} input row {i}: a label carries fields beyond LABEL_FIELDS"
                    )


def check_installed_agent(installed_types: Path, agent: str = AGENT) -> None:
    p = Path(installed_types)
    if agent not in RATER_PINS:
        raise RunError(f"agent {agent!r} is not a round-14 rater type")
    if not p.is_file():
        raise RunError(f"{p}: missing — run round_audit.py check-installed first")
    rec = json.loads(p.read_text(encoding="utf-8")).get(agent, {})
    got = rec.get("sha256")
    if got != RATER_PINS[agent]:
        raise RunError(
            f"installed {agent} sha256 {got} is not the pin {RATER_PINS[agent][:12]}… (run check-installed)"
        )
    if rec.get("model") not in (None, RATER_MODEL[agent]):
        raise RunError(f"installed {agent} model {rec.get('model')!r} is not {RATER_MODEL[agent]}")


def _mark_time(root: Path, pass_name: str) -> datetime:
    sp = root / "passes" / f"{pass_name}.start.json"
    if not sp.is_file():
        raise RunError(f"pass {pass_name}: no mark record")
    raw = json.loads(sp.read_text(encoding="utf-8")).get("start")
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError as exc:
        raise RunError(f"pass {pass_name}: its mark has no readable start time") from exc
    if t.tzinfo is None:
        raise RunError(f"pass {pass_name}: its mark's start time has no zone")
    return t


def expected_agent(root: Path, pass_name: str) -> str:
    """r11: the rater a pass must name, read from its own mark — Fable before R11_CUTOFF, Opus at or after it."""
    cut = datetime.fromisoformat(R11_CUTOFF)
    return AGENT if _mark_time(root, pass_name) < cut else AGENT_OPUS


def model_audit(root: Path, pass_name: str, dirs: Sequence[Path]) -> tuple[int, dict[str, Any]]:
    """r11: every transcript of each marked shard (task text = its prompt path, started after the mark — the
    round_audit match) ran ONLY the model its agent type pins (RATER_MODEL; installed-types.json must agree);
    harness '<synthetic>' error rows are not a model's turn. Writes passes/<P>.models.json. Counts only."""
    sp = root / "passes" / f"{pass_name}.start.json"
    if not sp.is_file():
        raise RunError(f"pass {pass_name}: not marked")
    rec = json.loads(sp.read_text(encoding="utf-8"))
    start = _mark_time(root, pass_name)
    installed = json.loads((root / "passes" / "installed-types.json").read_text(encoding="utf-8"))
    trans = RA._transcripts([Path(d) for d in dirs])
    by: dict[str, str] = {}
    for s in rec["shards"]:
        agent = s.get("agent")
        if agent not in RATER_MODEL:
            by[s["shard_id"]] = "unknown_agent"
            continue
        want = RATER_MODEL[agent]
        if installed.get(agent, {}).get("model") != want:
            by[s["shard_id"]] = "installed_model_differs"
            continue
        forms = {s["prompt_path"], str(Path(s["prompt_path"]).resolve())}
        got = [
            rows
            for _f, rows, text, ts in trans
            if text in forms and (t := RA._ts(ts)) is not None and t >= start
        ]
        if not got:
            by[s["shard_id"]] = "no_transcript"
            continue
        models = {
            str(r.get("message", {}).get("model") or "<synthetic>")
            for rows in got
            for r in rows
            if r.get("type") == "assistant"
        } - {"<synthetic>"}
        by[s["shard_id"]] = (
            "ok" if models == {want} else ("no_model_turn" if not models else "model_differs")
        )
    summary = {
        "pass": pass_name,
        "shards": len(by),
        "ok": sum(1 for v in by.values() if v == "ok"),
        "classes": dict(sorted(Counter(v for v in by.values() if v != "ok").items())),
    }
    (root / "passes" / f"{pass_name}.models.json").write_text(
        json.dumps(
            {**summary, "mark_start": rec.get("start"), "by_shard": dict(sorted(by.items()))},
            indent=1,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return (0 if summary["ok"] == len(by) else 2), summary


def _require_models(root: Path, pass_name: str, sids: Sequence[str]) -> None:
    p = root / "passes" / f"{pass_name}.models.json"
    if not p.is_file():
        raise RunError(f"pass {pass_name}: no model record — run model-audit first (r11)")
    rec = json.loads(p.read_text(encoding="utf-8"))
    mark = json.loads((root / "passes" / f"{pass_name}.start.json").read_text(encoding="utf-8"))
    if rec.get("mark_start") != mark.get("start"):
        raise RunError(f"pass {pass_name}: its model record is not bound to its current mark (r11)")
    by = rec.get("by_shard") or {}
    bad = [sid for sid in sids if by.get(sid) != "ok"]
    if bad:
        raise RunError(
            f"pass {pass_name}: {len(bad)} covered shard(s) not on the pinned model (r11)"
        )


def _require_agent(root: Path, pass_name: str, shards: Mapping[str, Mapping]) -> None:
    want = expected_agent(root, pass_name)
    for sid, s in shards.items():
        if s.get("agent") != want:
            raise RunError(
                f"pass {pass_name}: shard {sid} names {s.get('agent')!r}; a pass marked "
                f"{'before' if want == AGENT else 'at or after'} {R11_CUTOFF} names {want} (r11)"
            )


def render_wave(
    root: Path, wave: str, shards: Sequence[Sequence[Mapping]], *, agent: str = AGENT_OPUS
) -> Path:
    """One wave's inputs, prompts and manifest (the rater agent and rubric_path on every shard; r11: a wave rendered
    from r11 on names tcfa6-spot-rater-opus, R-142-242). Refuses before the installed agent's pin is on record, and
    when any input, prompt or the manifest exists."""
    _require_local_only(root)
    if wave not in WAVE_PASS:
        raise RunError(f"wave {wave!r}: want one of {sorted(WAVE_PASS)}")
    check_installed_agent(root / "passes" / "installed-types.json", agent)
    p = WAVE_PASS[wave]
    for rows in shards:
        check_input_fields(rows, p[0])
    rubric = _rubric_copy(root, p[0])
    man_path = root / "manifests" / f"{wave}.json"
    plan = []
    for i, rows in enumerate(shards, 1):
        sid = f"{wave}-{i:03d}"
        plan.append(
            (
                sid,
                rows,
                root / wave.lower() / "input" / f"{sid}.jsonl",
                root / wave.lower() / "output" / f"{sid}.jsonl",
                root / "prompts" / f"{sid}.prompt.txt",
            )
        )
    for f in [man_path] + [x for _, _, inp, _, pr in plan for x in (inp, pr)]:
        if f.exists():
            raise RunError(f"{f} exists — never overwritten")  # m3
    recs = []
    for sid, rows, inp, out, prompt in plan:
        out.parent.mkdir(parents=True, exist_ok=True)
        _wj(inp, rows)
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text(
            R4.prompt_text(p, rubric, inp, out, shard=int(sid[-3:]), of=len(plan)), encoding="utf-8"
        )
        recs.append(
            {
                "wave": wave,
                "shard_id": sid,
                "agent": agent,
                "prompt_path": str(prompt),
                "render_path": str(inp),
                "output_path": str(out),
                "rubric_path": str(rubric),
                "units": len(rows),
                "canaries": 0,
            }
        )
    man_path.parent.mkdir(parents=True, exist_ok=True)
    man_path.write_text(
        json.dumps(
            {"wave": wave, "rubric_sha256": R4.RUBRIC_SHA256[p[0]], "shards": recs},
            indent=1,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    check_manifest(man_path)
    return man_path


def check_manifest(path: Path) -> dict[str, Any]:
    """The manifest-agent guard (D-234 m2): every shard names a round-14 rater type (r11: the Fable rater or its Opus
    fork; WHICH one a pass must name is read from its mark, expected_agent) and a pinned rubric_path. A re-dispatch
    (<wave>-RDn) or split-half (<wave>-SP<nnn><a|b>) manifest is checked under its wave's pass."""
    man = json.loads(Path(path).read_text(encoding="utf-8"))
    wave = str(man.get("wave", "")).split("-")[0]
    if wave not in WAVE_PASS:
        raise RunError(f"{path}: wave {man.get('wave')!r}")
    k = WAVE_PASS[wave][0]
    for s in man.get("shards", []):
        if s.get("agent") not in RATER_PINS:
            raise RunError(
                f"{path}: shard {s.get('shard_id')} names agent {s.get('agent')!r}, not a round-14 rater type"
            )
        rp = s.get("rubric_path")
        if not rp or not Path(rp).is_file() or _sha(Path(rp)) != R4.RUBRIC_SHA256[k]:
            raise RunError(f"{path}: shard {s.get('shard_id')} has no pinned pass-{k} rubric_path")
    return man


_MARK_KEYS = ("output_path", "prompt_path", "render_path", "rubric_path", "agent")


def _covered(
    root: Path, pass_name: str, wave: str, shards: Mapping[str, Mapping]
) -> dict[str, str]:
    """{shard id: audited sha256} of one audit pass, refusing unless it covers EXACTLY ``shards`` of ``wave``."""
    try:
        RA.require_audit(root, pass_name)
    except RA.AuditError as exc:
        raise RunError(f"pass {pass_name}: {exc}") from exc
    audit = json.loads((root / "passes" / f"{pass_name}.audit.json").read_text(encoding="utf-8"))
    start = json.loads((root / "passes" / f"{pass_name}.start.json").read_text(encoding="utf-8"))
    outputs = audit.get("outputs") or {}
    if not outputs or set(outputs) != set(shards):
        raise RunError(
            f"pass {pass_name}: its audit covers {sorted(outputs)}, not the shards {sorted(shards)}"
        )
    if start.get("waves") != [wave]:
        raise RunError(f"pass {pass_name}: its mark names waves {start.get('waves')}, not [{wave}]")
    marked = {s.get("shard_id"): s for s in start.get("shards", [])}
    if set(marked) != set(shards):
        raise RunError(f"pass {pass_name}: its mark covers {sorted(marked)}, not {sorted(shards)}")
    for sid, s in shards.items():
        for key in _MARK_KEYS:
            if marked[sid].get(key) != s.get(key):
                raise RunError(
                    f"pass {pass_name}: shard {sid}'s marked {key} is not the manifest's"
                )
    _require_agent(root, pass_name, shards)
    _require_models(root, pass_name, sorted(shards))
    return {sid: str(sha) for sid, sha in outputs.items()}


def read_wave(root: Path, wave: str) -> dict[str, list[dict]]:
    """A wave's outputs, read ONLY after a clean audit bound to the same bytes covers every shard (D-244 MAJOR 1).
    A shard re-dispatched alone is covered by its re-dispatch pass (passes/<wave>.redispatch.json)."""
    man = check_manifest(root / "manifests" / f"{wave}.json")
    shards = {s["shard_id"]: s for s in man["shards"]}
    if not shards:
        raise RunError(f"wave {wave}: no shard")
    rd_path = root / "passes" / f"{wave}.redispatch.json"
    rd: dict[str, str] = (
        json.loads(rd_path.read_text(encoding="utf-8")) if rd_path.is_file() else {}
    )
    sp_path = root / "passes" / f"{wave}.split.json"
    split: dict[str, list[str]] = (
        json.loads(sp_path.read_text(encoding="utf-8")) if sp_path.is_file() else {}
    )
    if set(split) - set(shards) or set(rd) - set(shards):
        raise RunError(
            f"wave {wave}: a re-dispatch or split record names a shard not in the manifest"
        )
    rd = {
        sid: p for sid, p in rd.items() if sid not in split
    }  # a split shard is read from its halves
    base = {sid: s for sid, s in shards.items() if sid not in rd and sid not in split}
    want: dict[str, str] = {}
    if not rd and not split:
        want.update(_covered(root, wave, wave, shards))
    elif base:
        want.update(_covered_subset(root, wave, base, shards))
    if wave in R11_FROZEN_FABLE and expected_agent(root, wave) == AGENT:
        # r11: the shards read from FABLE outputs (the wave's own audit, or a pre-r11 Fable re-dispatch) are exactly
        # the frozen list; every other shard is read from an Opus pass (re-dispatch or split).
        fable_read = set(base) | {sid for sid, p in rd.items() if expected_agent(root, p) == AGENT}
        frozen = r11_fable_list(wave)
        if frozenset(fable_read) != frozen:
            raise RunError(
                f"wave {wave}: its Fable-read shards ({len(fable_read)}) are not the frozen r11 list ({len(frozen)})"
            )
    if wave in R11_NO_FABLE and (
        (base and expected_agent(root, wave) == AGENT)
        or any(expected_agent(root, p) == AGENT for p in rd.values())
    ):
        raise RunError(f"wave {wave}: r11 reads no shard of it from a Fable output")
    for sid, rd_pass in rd.items():
        rd_man = check_manifest(root / "manifests" / f"{rd_pass}.json")
        if [s["shard_id"] for s in rd_man["shards"]] != [sid]:
            raise RunError(f"re-dispatch {rd_pass}: not exactly shard {sid}")
        rd_rec = rd_man["shards"][0]
        for key in set(rd_rec) | set(shards[sid]):
            if key != "agent" and rd_rec.get(key) != shards[sid].get(key):
                raise RunError(f"re-dispatch {rd_pass}: its {key} is not the wave manifest's")
        want.update(_covered(root, rd_pass, rd_pass, {sid: rd_rec}))
    out: dict[str, list[dict]] = {}
    for sid, s in shards.items():
        if sid in split:
            out[sid] = _read_split(root, wave, sid, s, split[sid])
            continue
        raw = Path(s["output_path"]).read_bytes()  # read ONCE
        if hashlib.sha256(raw).hexdigest() != want[sid]:
            raise RunError(f"wave {wave}: shard {sid}'s bytes are not the audited bytes")
        out[sid] = [json.loads(x) for x in raw.decode("utf-8").splitlines() if x.strip()]
    return out


#: r11: the pre-r11 waves whose Fable-read shards are frozen (wave -> (list file, sha256)).
R11_FROZEN_FABLE = {"L2": (R11_FABLE_L2_LIST, R11_FABLE_L2_SHA256)}
#: r11 fold (review MINOR-1): pre-r11 waves that hold NO Fable-read shard (R2: marked 12:45Z, never dispatched).
R11_NO_FABLE = frozenset({"R2"})


def r11_fable_list(wave: str) -> frozenset[str]:
    path, sha = R11_FROZEN_FABLE[wave]
    if _sha(path) != sha:
        raise RunError(f"{path}: not the pinned r11 Fable list")
    return frozenset(x.strip() for x in path.read_text(encoding="utf-8").splitlines() if x.strip())


SPLIT_SUFFIXES = ("a", "b")


def _read_split(
    root: Path, wave: str, sid: str, s: Mapping[str, Any], halves: Sequence[str]
) -> list[dict]:
    """r11 / D-441: a shard split once into two halves (tc_fa_6_round14_r11.split_shard), each its own pass with its
    own mark, audit and model record. The halves' inputs must be, byte for byte and in order, the shard's input; each
    half is covered like a re-dispatch (one shard, the wave's rubric); the rows are the half outputs in order."""
    if len(halves) != 2:
        raise RunError(f"wave {wave}: shard {sid}'s split names {len(halves)} halves, not 2")
    rows: list[dict] = []
    raw_in = b""
    for suffix, hp in zip(SPLIT_SUFFIXES, halves, strict=True):
        hm = check_manifest(root / "manifests" / f"{hp}.json")
        if str(hm.get("wave")) != hp or len(hm["shards"]) != 1:
            raise RunError(f"split half {hp}: not one shard of its own pass")
        h = hm["shards"][0]
        if h.get("shard_id") != f"{sid}{suffix}" or h.get("split_of") != sid:
            raise RunError(f"split half {hp}: not half {suffix} of shard {sid}")
        if h.get("rubric_path") != s.get("rubric_path"):
            raise RunError(f"split half {hp}: not the shard's rubric")
        raw_in += Path(h["render_path"]).read_bytes()
        sha = _covered(root, hp, hp, {h["shard_id"]: h})[h["shard_id"]]
        raw = Path(h["output_path"]).read_bytes()  # read ONCE
        if hashlib.sha256(raw).hexdigest() != sha:
            raise RunError(f"split half {hp}: its bytes are not the audited bytes")
        rows += [json.loads(x) for x in raw.decode("utf-8").splitlines() if x.strip()]
    if raw_in != Path(s["render_path"]).read_bytes():
        raise RunError(f"wave {wave}: shard {sid}'s halves are not its input, in order")
    return rows


def _covered_subset(
    root: Path, wave: str, base: Mapping[str, Mapping], shards: Mapping[str, Mapping]
) -> dict:
    """The wave's own audit when some of its shards were re-dispatched alone: it must be clean, cover EXACTLY the
    wave's shards (marked with the manifest's paths, rubric and agent) and name only this wave; the sha256 of the
    shards NOT re-dispatched is taken from it (the re-dispatched shards' bytes moved after it, by design)."""
    ap, sp = root / "passes" / f"{wave}.audit.json", root / "passes" / f"{wave}.start.json"
    if not ap.is_file() or not sp.is_file():
        raise RunError(f"wave {wave}: no audit / mark record")
    audit = json.loads(ap.read_text(encoding="utf-8"))
    start = json.loads(sp.read_text(encoding="utf-8"))
    outputs = audit.get("outputs") or {}
    if start.get("waves") != [wave]:
        raise RunError(f"pass {wave}: its mark does not name exactly this wave")
    if not audit.get("ok"):
        # D-246: a not-ok wave audit is accepted only when EVERY non-clean shard was re-dispatched alone and every
        # other shard is clean (by_shard) with its bytes recorded.
        by = audit.get("by_shard") or {}
        if set(by) != set(shards):
            raise RunError(f"pass {wave}: its audit is not clean and does not classify every shard")
        unclean = {sid for sid, v in by.items() if v != "clean"}
        if not unclean <= set(shards) - set(base):
            raise RunError(
                f"pass {wave}: its audit is not clean on shards that were not re-dispatched"
            )
    if not outputs or not set(base) <= set(outputs):
        raise RunError(f"pass {wave}: its audit records no bytes for the shards not re-dispatched")
    marked = {s.get("shard_id"): s for s in start.get("shards", [])}
    if set(marked) != set(shards):
        raise RunError(f"pass {wave}: its mark does not cover exactly the wave's shards")
    for sid, sh in shards.items():
        for key in _MARK_KEYS:
            if marked[sid].get(key) != sh.get(key):
                raise RunError(f"pass {wave}: shard {sid}'s marked {key} is not the manifest's")
    _require_agent(root, wave, base)
    _require_models(root, wave, sorted(base))
    return {sid: str(outputs[sid]) for sid in base}


def redispatch(root: Path, wave: str, shard_id: str, *, agent: str = AGENT_OPUS) -> Path:
    """ONE shard of a multi-shard wave: its output moved aside, a one-shard manifest <wave>-RD<n> with the SAME
    paths, recorded in passes/<wave>.redispatch.json. The controller then marks / dispatches / audits that pass.
    r11: the re-dispatch names ``agent`` (Opus, R-142-242; its pin must be on record); pass 1 is closed once its union
    is recorded (no pass-1 shard is re-labelled under r11); a split shard is never re-dispatched."""
    if wave not in WAVE_PASS:
        raise RunError(f"wave {wave!r}: a re-dispatch names a whole wave (never an -RD / -SP pass)")
    check_installed_agent(root / "passes" / "installed-types.json", agent)
    man = check_manifest(root / "manifests" / f"{wave}.json")
    s = next((x for x in man["shards"] if x["shard_id"] == shard_id), None)
    if s is None:
        raise RunError(f"wave {wave}: no shard {shard_id}")
    if wave in R11_FROZEN_FABLE and shard_id in r11_fable_list(wave):
        raise RunError(
            f"wave {wave}: shard {shard_id} is on the frozen r11 Fable list — never re-dispatched (r11)"
        )
    if WAVE_PASS[wave].startswith("1") and (root / f"pass1-{wave[0]}" / "union.sha256").is_file():
        raise RunError(
            f"wave {wave}: pass 1 is closed (its union is recorded) — r11 re-labels no pass-1 shard"
        )
    sp_path = root / "passes" / f"{wave}.split.json"
    if sp_path.is_file() and shard_id in json.loads(sp_path.read_text(encoding="utf-8")):
        raise RunError(
            f"wave {wave}: shard {shard_id} is split — a split shard is never re-dispatched"
        )
    rd_path = root / "passes" / f"{wave}.redispatch.json"
    rd: dict[str, str] = (
        json.loads(rd_path.read_text(encoding="utf-8")) if rd_path.is_file() else {}
    )
    # r11 fold (review MAJOR-1): the first unused pass name — a shard's second re-dispatch replaces its rd entry, so
    # a count of entries would reuse a live name.
    n = 1
    while (root / "manifests" / f"{wave}-RD{n}.json").exists() or (
        root / "passes" / f"{wave}-RD{n}.start.json"
    ).exists():
        n += 1
    name = f"{wave}-RD{n}"
    out = Path(s["output_path"])
    if out.exists():
        aside = out.with_name(out.name + f".aside-{name}")
        out.rename(aside)
    m = root / "manifests" / f"{name}.json"
    m.write_text(
        json.dumps(
            {
                "wave": name,
                "rubric_sha256": man["rubric_sha256"],
                "shards": [{**s, "agent": agent}],
            },
            indent=1,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    rd[shard_id] = name
    rd_path.parent.mkdir(parents=True, exist_ok=True)
    rd_path.write_text(json.dumps(rd, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return m


# --------------------------------------------------------------------------------------------- pool, union, passes


def lane_pool(rows: Sequence[Mapping]) -> list[dict]:
    """The blind lane input: both arms of every cell in ONE pool, the pass-1 fields only, one shuffle (the shipped
    md5 order of lang_spot_check lane-pool)."""
    seen: dict[str, dict] = {}
    for r in rows:
        seen.setdefault(str(r["chunk_id"]), {k: r[k] for k in INPUT_FIELDS["1"]})
    return sorted(seen.values(), key=lambda c: hashlib.md5(str(c["chunk_id"]).encode()).hexdigest())


def pass1_union(
    root: Path, texts: dict[str, str], *, prefix: str = "L"
) -> tuple[list[dict], dict[str, int]]:
    """<prefix>1A and <prefix>1B read through read_wave, the tree re-asserted in process, the pinned union with its
    UNDECIDED marks -> pass1-<prefix>/union.jsonl (+ the two lanes, the marks); prints the counts and the step-6
    note. prefix L = the round, R = the re-label slice, C = the G-4 canary."""
    assert_in_process_tree(_tree(root))
    a = [r for rows in read_wave(root, f"{prefix}1A").values() for r in rows]
    b = [r for rows in read_wave(root, f"{prefix}1B").values() for r in rows]
    union, counts, marked = R4.union_with_undecided_marks(a, b, texts)
    d = root / f"pass1-{prefix}"
    _wj(d / "union.jsonl", union)
    _wj(d / "pass1a.jsonl", a)
    _wj(d / "pass1b.jsonl", b)
    (d / "union-marks.json").write_text(
        json.dumps(sorted(list(k) for k in marked), ensure_ascii=False) + "\n", encoding="utf-8"
    )
    record_union_sha(root, prefix)
    print(f"UNION counts {json.dumps(counts, sort_keys=True)}; step 6: {STEP6_NOTE}")
    return union, counts


def record_union_sha(root: Path, prefix: str) -> str:
    d = root / f"pass1-{prefix}"
    sha = _sha(d / "union.jsonl")
    (d / "union.sha256").write_text(sha + "\n", encoding="utf-8")
    return sha


def check_union_sha(root: Path, prefix: str) -> None:
    d = root / f"pass1-{prefix}"
    rec = d / "union.sha256"
    if not rec.is_file() or rec.read_text(encoding="utf-8").strip() != _sha(d / "union.jsonl"):
        raise RunError(f"{d / 'union.jsonl'} changed since pass1_union (or was not written by it)")


def pass2_rows(union: Sequence[Mapping], texts: Mapping[str, str]) -> list[dict]:
    """One line per chunk: chunk_id, text, labels[] (LABEL_FIELDS only), the chunk's rows shuffled by the pass-2 seed."""
    by: dict[str, list[dict]] = defaultdict(list)
    for r in union:
        by[str(r["chunk_id"])].append({k: r[k] for k in LABEL_FIELDS})
    out = []
    for cid, labels in by.items():
        random.Random(f"{SEED_PASS2}|{cid}").shuffle(labels)
        out.append({"chunk_id": cid, "text": texts[cid], "labels": labels})
    return out


def pass3_rows(pass2_out: Sequence[Mapping], texts: Mapping[str, str]) -> list[dict]:
    """One line per chunk with pass-2 additions: chunk_id, text, labels[] = the additions (LABEL_FIELDS only)."""
    by: dict[str, list[dict]] = defaultdict(list)
    for r in pass2_out:
        if r.get("added") is True:
            by[str(r["chunk_id"])].append({k: r[k] for k in LABEL_FIELDS})
    return [{"chunk_id": cid, "text": texts[cid], "labels": labs} for cid, labs in by.items()]


def canary_shard(root: Path) -> list[dict]:
    """G-4's full-size canary on a THROWAWAY root holding a 5 + 5 draw (draw/<cell>-fa.jsonl, -en.jsonl) and its
    pool: the draw chunks first, then pool chunks (tc_fa_6_round4.build_canary: 30 chunks / 45,000 characters, at
    least half Persian), pass-1 fields only; its characters and chunks are printed."""
    pool = {str(c["chunk_id"]): c for c in _rj(root / "pool.jsonl")}
    fa_ids: list[str] = []
    en_ids: list[str] = []
    for f in sorted((root / "draw").glob("*-fa.jsonl")):
        fa_ids += [str(r["chunk_id"]) for r in _rj(f)]
    for f in sorted((root / "draw").glob("*-en.jsonl")):
        en_ids += [str(r["chunk_id"]) for r in _rj(f)]
    draw_fa = [pool[c] for c in fa_ids[:5]]
    draw_en = [pool[c] for c in en_ids[:5]]
    pool_fa = [pool[c] for c in fa_ids[5:]]
    pool_en = [pool[c] for c in en_ids[5:]]
    shard = [dict(c) for c in R4.build_canary(draw_fa, draw_en, pool_fa, pool_en, seed=SEED_CANARY)]
    print(f"CANARY chunks {len(shard)} characters {sum(len(str(c['text'])) for c in shard)}")
    return shard


def relabel_shard(shards: Sequence[Sequence[Mapping]]) -> int:
    """The re-label slice: the index of the one pass-1 shard labelled again by fresh lanes (seeded)."""
    if not shards:
        raise RunError("no shard to re-label")
    return min(
        range(len(shards)),
        key=lambda i: hashlib.sha256(f"{SEED_RELABEL}\x1f{i}".encode()).hexdigest(),
    )


# --------------------------------------------------------------------------------------------- trim, units, census


def trim(
    sample: Sequence[Mapping], control_tables: int, *, max_share: float = TRIM_MAX_SHARE
) -> tuple[list[Mapping], int]:
    """r6 THE TRIM. ``sample`` is the Persian sample in its seeded draw order (each row has ``kind``). When the
    control's reachable tables are fewer than the sample's tables, the LAST tables in that order are dropped, up to
    ``max_share`` of the sample; beyond it the type is NOT READ. Returns (trimmed sample, tables dropped)."""
    tables = [i for i, r in enumerate(sample) if r["kind"] == "table"]
    short = len(tables) - control_tables
    if short <= 0:
        return list(sample), 0
    if short * 100 > round(max_share * 100) * len(sample):  # integer comparison (NIT)
        raise NotRead(
            f"the control holds {control_tables} tables against {len(tables)}: a trim of {short} is over "
            f"{max_share:.0%} of {len(sample)} — the type is not read (S2 re-read)"
        )
    drop = set(tables[-short:])
    return [r for i, r in enumerate(sample) if i not in drop], short


class ControlShort(RunError):
    """The registered control draw cannot fill the kind mix it was asked for (r8: a recorded refusal, never a
    SystemExit that leaves no counts file)."""


#: r8 THE CONTROL DRAW's fill order: tables first, then every other kind in name order.
CONTROL_FIRST_KIND = "table"


def control_draw(
    cands: Sequence[Any],
    want_kinds: Mapping[str, int],
    *,
    k: int = K,
    cap_share: float = CAP_SHARE,
    seed: str = DRAW_SEED,
) -> list[Any]:
    """r8 THE CONTROL DRAW (kind-matched to ``want_kinds``, the trimmed Persian sample's kind counts). One seeded md5
    order (the shipped draw's: lang_spot_check.seeded_md5 of the chunk id under ``seed``); a per-document cap of
    int(k x cap_share) = 80 on the document's TOTAL — the Persian arm's cap, never lowered with the trimmed sample's
    size; the kinds filled one after another, TABLES FIRST, then the other kinds in name order, each in the seeded
    order under what the document's cap leaves. Returns the drawn candidates in the seeded order; a kind it cannot
    fill raises ControlShort."""
    import lang_spot_check as L

    cap = int(k * cap_share)
    if cap < 1:
        raise RunError(f"per-document cap int({k} * {cap_share}) < 1")
    order = sorted(cands, key=lambda c: (L.seeded_md5(seed, c.chunk_id), c.chunk_id))
    kinds = sorted(want_kinds, key=lambda kd: (kd != CONTROL_FIRST_KIND, kd))
    per_doc: Counter = Counter()
    got: Counter = Counter()
    picked: set[str] = set()
    for kd in kinds:
        n = int(want_kinds[kd])
        for c in order:
            if got[kd] >= n:
                break
            if c.kind != kd or per_doc[c.doc_id] >= cap:
                continue
            picked.add(c.chunk_id)
            per_doc[c.doc_id] += 1
            got[kd] += 1
    short = {kd: (int(n), got[kd]) for kd, n in sorted(want_kinds.items()) if got[kd] < n}
    if short:
        raise ControlShort(
            f"control pool is short on kinds {short} (want, have) under the per-document cap {cap} (r8 control draw)"
        )
    return [c for c in order if c.chunk_id in picked]


def reachable_tables(
    cands: Sequence[Any],
    other_kinds: Mapping[str, int],
    *,
    k: int = K,
    cap_share: float = CAP_SHARE,
    seed: str = DRAW_SEED,
) -> int:
    """r8: the control's TRUE table capacity for a sample — the largest table count the registered control draw
    (control_draw) ACCEPTS together with the sample's other-kind quotas ``other_kinds`` (the trim drops tables only,
    so these quotas are the trimmed sample's too). Computed by the draw itself, so the text and tables sharing a
    document's cap is counted (r7's per-kind count was not: p14). With tables first and a fixed cap, acceptance is
    monotone in the table count; the search still runs down from the per-kind bound and returns the first accepted.
    The other kinds alone short raises ControlShort."""
    if "table" in other_kinds:
        raise RunError("other_kinds names the table kind")
    cap = int(k * cap_share)
    per: Counter = Counter(c.doc_id for c in cands if c.kind == "table")
    for m in range(sum(min(cap, n) for n in per.values()), 0, -1):
        try:
            control_draw(cands, {**other_kinds, "table": m}, k=k, cap_share=cap_share, seed=seed)
        except ControlShort:
            continue
        return m
    # no table fits: the other kinds alone must fill, else this raises ControlShort
    control_draw(cands, dict(other_kinds), k=k, cap_share=cap_share, seed=seed)
    return 0


def _sample_control(
    conn: Any, cands: Sequence[Any], want_kinds: Mapping[str, int], *, source_type: str
) -> list:
    """The control arm's SampledClaim rows: control_draw over the draw's own FIT candidates (L._FIT_CHUNKS_SQL), then
    lang_spot_check._sample_chunks' own tail, statement for statement (its claims SQL, its text SQL, one seeded claim
    per chunk by pick_claim under DRAW_SEED) — the pinned lang_spot_check bytes are not edited."""
    import lang_spot_check as L
    from sqlalchemy import text

    drawn = control_draw(cands, want_kinds)
    ids = [c.chunk_id for c in drawn]
    claim_rows = conn.execute(
        text(L._DRAWN_CLAIMS_SQL), {"ids": ids, "source_type": source_type, "claim_language": None}
    ).all()
    texts = {
        str(r._mapping["chunk_id"]): str(r._mapping["text"])
        for r in conn.execute(text(L._CHUNK_TEXT_SQL), {"ids": ids}).all()
    }
    by_chunk: dict[str, list] = defaultdict(list)
    for row in L._rows_to_sample(claim_rows, "en", doc_language="en", claim_language=None):
        by_chunk[row.chunk_id].append(row)
    out: list = []
    for c in drawn:
        if not by_chunk[c.chunk_id]:
            raise RunError(
                "a drawn control chunk has no sampleable claim (the FIT query and the claims query differ)"
            )
        picked = L.pick_claim(by_chunk[c.chunk_id], seed=DRAW_SEED)
        picked.chunk_text = texts[c.chunk_id]
        out.append(picked)
    return out


def units(arms: Mapping[str, Mapping[str, int]], *, decisive: int = DECISIVE_N) -> dict[str, str]:
    """The 350-at-both-arms rule: {cell: 'unit' | 'pooled'} from {cell: {'fa': n, 'en': n}}."""
    return {
        c: ("unit" if a["fa"] >= decisive and a["en"] >= decisive else "pooled")
        for c, a in arms.items()
    }


def f9_from_candidates(
    cands: Sequence[Any], sha_of: Mapping[str, str], registered: set[str]
) -> dict[str, Any]:
    """F9 (D-246): built from the DRAW'S OWN candidates (L._FIT_CHUNKS_SQL for the arm's language and the cell's
    source type — the claims' source type, not documents.source_type), grouped by document. Per document each kind is
    capped at the draw's per-document cap of 80 — a BOUND on r6's per-document TOTAL cap (a document can never give
    more than 80 chunks of either kind; together the two kinds may exceed what the draw takes from it). Returns the
    reachable chunks by kind, those of documents on neither registered list, and the cell_not_read flag (more than
    5 % of an arm's reachable chunks of either kind)."""
    cap = int(K * CAP_SHARE)
    per: dict[str, Counter] = defaultdict(Counter)
    for c in cands:
        per[str(c.doc_id)][str(c.kind)] += 1
    tot = {"text": 0, "table": 0}
    other = {"documents": 0, "text": 0, "table": 0}
    for doc, kinds in per.items():
        reach = {kd: min(cap, kinds.get(kd, 0)) for kd in ("text", "table")}
        for kd in ("text", "table"):
            tot[kd] += reach[kd]
        if sha_of.get(doc) not in registered:
            other["documents"] += 1
            for kd in ("text", "table"):
                other[kd] += reach[kd]
    over = any(tot[kd] and other[kd] * 100 > 5 * tot[kd] for kd in ("text", "table"))
    return {"reachable": tot, "other_subset_member": other, "cell_not_read": over}


# --------------------------------------------------------------------------------------------- the draw (DB)


_CENSUS_SQL = (
    "SELECT d.source_type::text AS st, count(*) AS n FROM km.claims c JOIN km.documents d USING (doc_id)"
    " WHERE c.language = 'fa' AND c.superseded_by IS NULL GROUP BY 1"
)
_CHUNK_CLAIMS_SQL = (
    "SELECT c.claim_id, c.doc_id, d.sha256, c.chunk_id, c.source_type::text AS source_type, ch.kind, c.language,"
    " c.entity_surface, c.attribute_surface AS attribute, c.value_raw, c.quote, c.char_start, c.char_end, c.value_norm"
    "  FROM km.claims c JOIN km.documents d USING (doc_id) JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    " WHERE c.chunk_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL"
)  # lang_spot_check chunk-claims' statement, run inside the draw's one transaction
_DOC_SHA_SQL = "SELECT doc_id::text AS doc_id, sha256 FROM km.documents WHERE doc_id = ANY(CAST(:ids AS uuid[]))"
#: PREREG r9 (D-431): km.claims.claim_id is TEXT (64-hex ids; information_schema on km_clone_ing2), so the drawn
#: claims' extractor stamps are read with a text[] cast — r8's uuid[] cast raised "operator does not exist: text =
#: uuid" after the samples were drawn (run log 5.4). chunk_id and doc_id are uuid (their casts above are right).
_DRAWN_VERSIONS_SQL = "SELECT extractor_version, count(*) FROM km.claims WHERE claim_id = ANY(CAST(:ids AS text[])) GROUP BY 1"


def _ns(**kw: Any) -> argparse.Namespace:
    base = {
        "claim_language": None,
        "k": K,
        "per_doc_cap_share": CAP_SHARE,
        "seed": DRAW_SEED,
        "match_kind_mix": None,
        "unit": "chunk",
    }
    base.update(kw)
    return argparse.Namespace(**base)


def draw(
    root: Path,
    *,
    expect_db: str,
    derived: Path,
    fa_list: Path,
    control_list: Path,
    manifest: Path,
    engine_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """The draw of record (r6 steps 6 and 3): ONE READ ONLY transaction with statement_timeout on the clone."""
    import lang_spot_check as L
    from sqlalchemy import text

    _require_local_only(root)
    guard_db_name(expect_db)  # before any connection
    for name in ("draw", "pool.jsonl", "identity.json", "draw-counts.json"):
        if (root / name).exists():
            raise RunError(f"{root / name} exists — a draw is never re-taken into the same root")
    if not Path(derived).is_dir():
        raise RunError(f"--derived {derived}: not a directory (no default)")
    tree = _tree(root)
    assert_in_process_tree(tree)
    dsn = os.environ.get("KM_DATABASE_URL", "")
    if not dsn:
        raise RunError("KM_DATABASE_URL unset (the DSN comes from the environment, never argv)")
    fa_reg = set(Path(fa_list).read_text().split())
    en_reg = set(Path(control_list).read_text().split())
    if engine_factory is None:
        from sqlalchemy import create_engine

        engine = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1))
    else:
        engine = engine_factory(dsn)
    L.CANON_ROOT = Path(derived) / "canon"
    rec: dict[str, Any] = {"cells": {}, "f9": {}}
    samples: dict[str, dict[str, list]] = {}
    with engine.connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '120s'"))
        check_connected(str(conn.execute(text("SELECT current_database()")).scalar()))
        rec["census"] = {str(r.st): int(r.n) for r in conn.execute(text(_CENSUS_SQL)).all()}
        migs = int(conn.execute(text("SELECT count(*) FROM km.schema_migrations")).scalar() or 0)
        for st in CELLS:
            cands: dict[str, list] = {}
            for lang in ("fa", "en"):
                cands[lang] = [
                    L.ChunkCandidate(str(r._mapping["chunk_id"]), str(r._mapping["doc_id"]), str(r._mapping["kind"]))
                    for r in conn.execute(
                        text(L._FIT_CHUNKS_SQL),
                        {"doc_language": lang, "label": lang, "min_chars": L.FIT_MIN_CHARS, "source_type": st,
                         "claim_language": None},
                    ).all()
                ]  # fmt: skip
            doc_ids = sorted({c.doc_id for arm in cands.values() for c in arm})
            sha_of = {
                str(r._mapping["doc_id"]): str(r._mapping["sha256"])
                for r in conn.execute(text(_DOC_SHA_SQL), {"ids": doc_ids}).all()
            }
            flagged = False
            for lang, reg in (("fa", fa_reg), ("en", en_reg)):
                rec["f9"][f"{st}/{lang}"] = f9_from_candidates(cands[lang], sha_of, reg)
                flagged = flagged or rec["f9"][f"{st}/{lang}"]["cell_not_read"]
            if flagged:  # F9 BEFORE the cell is drawn (D-246)
                rec["cells"][st] = {"not_read": "F9 (S2 re-read)"}
                continue
            fa = L._sample_chunks(conn, _ns(doc_language="fa", label="fa", source_type=st))
            others = dict(Counter(r.kind for r in fa if r.kind != "table"))
            try:  # r8: the control's capacity from the registered control draw itself (reachable_tables)
                cap_t = reachable_tables(cands["en"], others)
                fa_t, dropped = trim([{"kind": r.kind, "row": r} for r in fa], cap_t)
            except (NotRead, ControlShort) as exc:
                rec["cells"][st] = {"not_read": f"trim: {exc}"}
                continue
            fa = [x["row"] for x in fa_t]
            _wj(root / "draw" / f"{st}-fa.jsonl", [L.asdict(r) for r in fa])
            want = dict(Counter(r.kind for r in fa))
            en = _sample_control(conn, cands["en"], want, source_type=st)  # r8 THE CONTROL DRAW
            if dict(Counter(r.kind for r in en)) != want:
                raise RunError(f"{st}: the control's kind mix differs from the trimmed sample's")
            _wj(root / "draw" / f"{st}-en.jsonl", [L.asdict(r) for r in en])
            samples[st] = {"fa": fa, "en": en}
            rec["cells"][st] = {
                "fa": len(fa),
                "en": len(en),
                "trim": dropped,
                "control_tables_reachable": cap_t,
                "kinds": want,
            }
        ids = sorted(
            {r.chunk_id for arms in samples.values() for arm in arms.values() for r in arm}
        )
        chunk_rows = conn.execute(
            text(
                "SELECT ch.chunk_id::text AS chunk_id, ch.kind, ch.section_path, ch.text,"
                "       d.filename AS title, d.source_type::text AS source_type"
                "  FROM km.chunks ch JOIN km.documents d USING (doc_id)"
                " WHERE ch.chunk_id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": ids},
        ).all()
        claim_ids: set[str] = set()
        for st, arms in samples.items():
            for lang, arm in arms.items():
                cids = sorted({r.chunk_id for r in arm})
                rows = conn.execute(text(_CHUNK_CLAIMS_SQL), {"ids": cids}).all()
                cc = L._rows_to_sample(rows, lang, doc_language=lang, claim_language=None)
                _wj(root / "draw" / f"{st}-{lang}.chunk-claims.jsonl", [L.asdict(r) for r in cc])
                claim_ids |= {r.claim_id for r in cc} | {r.claim_id for r in arm}
        versions = {
            str(r[0]): int(r[1])
            for r in conn.execute(text(_DRAWN_VERSIONS_SQL), {"ids": sorted(claim_ids)}).all()
        }
        conn.execute(text("ROLLBACK"))
    rec["units"] = units(
        {
            st: {"fa": c["fa"], "en": c["en"]}
            for st, c in rec["cells"].items()
            if "not_read" not in c
        }
    )
    rec["machine"] = {}
    for st in samples:
        for lang in ("fa", "en"):
            res = L.span_check(L.load_sample(root / "draw" / f"{st}-{lang}.jsonl"))
            full = L.asdict(res)
            full["mismatches"] = [L.redact_mismatch(m) for m in full["mismatches"]]
            (root / "draw" / f"{st}-{lang}.machine.json").write_text(
                json.dumps(full, indent=1), encoding="utf-8"
            )
            rec["machine"][f"{st}/{lang}"] = {
                "total": res.total,
                "span_ok": res.span_ok,
                "halt": res.halt_reason,
            }
    _wj(root / "pool.jsonl", lane_pool([dict(r._mapping) for r in chunk_rows]))
    identity = {
        "database": CLONE_DB,
        "migrations": migs,
        "manifest_sha256": _sha(Path(manifest)),
        "git_sha": tree["marker_sha"],
        "extractor_versions": versions,
        "tree": tree,
    }
    (root / "identity.json").write_text(
        json.dumps(identity, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    (root / "draw-counts.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return rec


# --------------------------------------------------------------------------------------------- scoring


def _concat(files: Sequence[Path], out: Path) -> None:
    _wj(out, [r for f in files for r in _rj(f)])


def build_score_run_dir(root: Path, kept: Sequence[str]) -> Path:
    """The pinned scorer's run-directory layout (r3-fold1 step 6) for the KEPT cells only: sample.jsonl,
    parity-en.jsonl, chunk-claims.jsonl, parity-chunk-claims.jsonl, lane-pool.jsonl, pass1/ (the union, its sha
    re-checked), pass2/ and pass3/ (read through read_wave)."""
    run = root / "score-run"
    if run.exists():
        raise RunError(f"{run} exists — never overwritten")
    d = root / "draw"
    _concat([d / f"{st}-fa.jsonl" for st in kept], run / "sample.jsonl")
    _concat([d / f"{st}-en.jsonl" for st in kept], run / "parity-en.jsonl")
    _concat([d / f"{st}-fa.chunk-claims.jsonl" for st in kept], run / "chunk-claims.jsonl")
    _concat([d / f"{st}-en.chunk-claims.jsonl" for st in kept], run / "parity-chunk-claims.jsonl")
    shutil.copyfile(root / "pool.jsonl", run / "lane-pool.jsonl")
    check_union_sha(root, "L")
    _wj(run / "pass1" / "union.jsonl", _rj(root / "pass1-L" / "union.jsonl"))
    for wave, name in (("L2", "pass2"), ("L3", "pass3")):
        for sid, rows in read_wave(root, wave).items():
            _wj(run / name / f"{sid}.jsonl", rows)
    return run


def score(root: Path, *, preconditions: Mapping[str, bool]) -> dict[str, Any]:
    """r6 step 9: guard_scoring, then the PINNED scorer in THIS process (tc_fa_6_score.read) on the kept cells —
    the units minus every not-read cell (F9 or the trim) — with the identity file, the census as the population and
    the machine leg of every kept cell and arm."""
    rec = guard_scoring(root)
    identity = json.loads((root / "identity.json").read_text(encoding="utf-8"))
    counts = json.loads((root / "draw-counts.json").read_text(encoding="utf-8"))
    kept = sorted(st for st in counts["units"] if "not_read" not in counts["cells"].get(st, {}))
    machine = counts.get("machine", {})
    machine_ok = bool(kept) and all(
        (m := machine.get(f"{st}/{lang}")) is not None
        and m["halt"] is None
        and m["span_ok"] == m["total"]
        for st in kept
        for lang in ("fa", "en")
    )
    run = build_score_run_dir(root, kept)
    cells = {st: c for st, c in T.load_run_dir(run).items() if st in kept}
    from km.common.lang import spot_check_recall_only_delta

    out = T.read(
        cells,
        {str(k): int(v) for k, v in counts["census"].items()},
        machine_ok=machine_ok,
        preconditions=dict(preconditions),
        identity=identity,
        recall_only_delta=spot_check_recall_only_delta(),
        # PREREG r7 P3: the live version of tree T (check_tree, re-asserted in process by guard_scoring)
        live_extractor_version=rec["live_extractor_version"],
    )
    (root / "scores-fa.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "utf-8"
    )
    lv = out["language_verdict"]
    print(
        f"TC-FA-6 LANGUAGE VERDICT {lv['verdict']}: {lv['reason']} (units {lv['units']}; kept cells {kept})"
    )
    return out


# --------------------------------------------------------------------------------------------- the CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="step", required=True)
    t = sub.add_parser("tree")
    t.add_argument("--root", type=Path, required=True)
    t.add_argument("--tree", type=Path, required=True)
    t.add_argument("--marker-sha", required=True, help="the sha the clone's persisted marker names")
    t.add_argument(
        "--marker-record",
        type=Path,
        required=True,
        help="the COMMITTED marker record (the runbook's L10)",
    )
    t.add_argument(
        "--expect-live-version",
        required=True,
        help="PREREG r7 step 3a: the version of record T must resolve to (typed from the PREREG, never defaulted)",
    )
    d = sub.add_parser("draw")
    for a in ("--root", "--derived", "--fa-list", "--control-list", "--manifest"):
        d.add_argument(a, type=Path, required=True)
    d.add_argument("--expect-db", required=True)
    r = sub.add_parser("render-pass1")
    r.add_argument("--root", type=Path, required=True)
    for name in ("union", "render-pass2", "render-pass3"):
        x = sub.add_parser(name)
        x.add_argument("--root", type=Path, required=True)
        x.add_argument(
            "--set",
            choices=("L", "R", "C"),
            default="L",
            help="the round, the re-label slice, the canary",
        )
    c = sub.add_parser(
        "render-canary", help="G-4 on a THROWAWAY root holding a 5 + 5 draw and its pool"
    )
    c.add_argument("--root", type=Path, required=True)
    rl = sub.add_parser("render-relabel")
    rl.add_argument("--root", type=Path, required=True)
    rd = sub.add_parser("redispatch")
    rd.add_argument("--root", type=Path, required=True)
    rd.add_argument("--wave", required=True)
    rd.add_argument("--shard", required=True)
    rd.add_argument("--agent", default=AGENT_OPUS, choices=sorted(RATER_PINS))
    ma = sub.add_parser("model-audit", help="r11: the model record of one marked pass")
    ma.add_argument("--root", type=Path, required=True)
    ma.add_argument("--pass", dest="pass_name", required=True)
    ma.add_argument("--transcripts", type=Path, action="append", required=True)
    gs = sub.add_parser("guard-scoring")
    gs.add_argument("--root", type=Path, required=True)
    sc = sub.add_parser("score", help="guard_scoring, then the pinned scorer in this process")
    sc.add_argument("--root", type=Path, required=True)
    sc.add_argument("--precondition", action="append", default=[], metavar="NAME=true|false")
    a = ap.parse_args(argv)
    try:
        root = _require_local_only(a.root.resolve())
        if a.step == "tree":
            rec_path = a.marker_record.resolve()
            subprocess.run(
                ["git", "-C", str(rec_path.parent), "ls-files", "--error-unmatch", str(rec_path)],
                check=True, capture_output=True,
            )  # fmt: skip
            sha = marker_sha_from_record(rec_path, a.marker_sha)
            tree_rec = check_tree(a.tree, sha)
            if tree_rec["live_extractor_version"] != a.expect_live_version:
                raise RunError(
                    f"T resolves the live extractor version {tree_rec['live_extractor_version']!r}, not the "
                    f"version of record {a.expect_live_version!r} (PREREG r7 step 3a: back to the owner)"
                )
            tree_rec["expect_live_version"] = a.expect_live_version  # PREREG r7 step 9 reads it
            tree_rec["marker_record"] = {"path": str(rec_path), "sha256": _sha(rec_path)}
            (root / "tree.json").parent.mkdir(parents=True, exist_ok=True)
            (root / "tree.json").write_text(json.dumps(tree_rec, indent=1) + "\n", "utf-8")
        elif a.step == "draw":
            rec = draw(
                root, expect_db=a.expect_db, derived=a.derived, fa_list=a.fa_list, control_list=a.control_list,
                manifest=a.manifest,
            )  # fmt: skip
            print(
                json.dumps(
                    {"cells": rec["cells"], "units": rec["units"], "f9": rec["f9"]}, sort_keys=True
                )
            )
        elif a.step == "render-pass1":
            pool = _rj(root / "pool.jsonl")
            for lane, wave in (("A", "L1A"), ("B", "L1B")):
                render_wave(root, wave, cut_shards(lane_order(pool, lane)))
        elif a.step == "union":
            texts = {str(c["chunk_id"]): str(c["text"]) for c in _rj(root / "pool.jsonl")}
            pass1_union(root, texts, prefix=a.set)
        elif a.step == "render-pass2":
            texts = {str(c["chunk_id"]): str(c["text"]) for c in _rj(root / "pool.jsonl")}
            check_union_sha(root, a.set)
            rows = pass2_rows(_rj(root / f"pass1-{a.set}" / "union.jsonl"), texts)
            render_wave(root, f"{a.set}2", cut_shards(rows))
        elif a.step == "render-pass3":
            texts = {str(c["chunk_id"]): str(c["text"]) for c in _rj(root / "pool.jsonl")}
            p2rows = [r for rows in read_wave(root, f"{a.set}2").values() for r in rows]
            render_wave(root, f"{a.set}3", cut_shards(pass3_rows(p2rows, texts)))
        elif a.step == "render-canary":
            shard = canary_shard(root)
            render_wave(root, "C1A", [shard])
            render_wave(root, "C1B", [lane_order(shard, "B")])
        elif a.step == "render-relabel":
            pool = _rj(root / "pool.jsonl")
            shards = cut_shards(lane_order(pool, "A"))
            pick = shards[relabel_shard(shards)]
            render_wave(root, "R1A", [pick])
            render_wave(root, "R1B", [lane_order(pick, "B")])
        elif a.step == "redispatch":
            print(redispatch(root, a.wave, a.shard, agent=a.agent))
        elif a.step == "model-audit":
            rc, summary = model_audit(root, a.pass_name, a.transcripts)
            print(
                f"MODEL-AUDIT {'OK' if rc == 0 else 'REFUSED'} "
                + json.dumps(summary, sort_keys=True)
            )
            return rc
        elif a.step == "score":
            pre: dict[str, bool] = {}
            for item in a.precondition:
                name, _, val = item.partition("=")
                if val not in ("true", "false"):
                    raise RunError(f"--precondition {item!r}: want NAME=true|false")
                pre[name] = val == "true"
            score(root, preconditions=pre)
        elif a.step == "guard-scoring":
            guard_scoring(root)
            print("GUARD-SCORING OK: the tree is the one recorded")
        return 0
    except (RunError, RA.AuditError, ValueError) as exc:
        print(f"RUN-ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
