#!/usr/bin/env python3
"""TC-FA-6 round 14 — the r11 helper (lane fa-read; PREREG-TC-FA-6 r11; D-441 split ruling; D-443 bridge canary).

Kept OUTSIDE the pinned run script (D-441: "a small deterministic helper outside the pinned run script"); the run
script's read_wave reads what ``split`` writes (passes/<wave>.split.json). No model, no network, no database.

  split     ONE shard of a multi-shard wave, split once into two halves (the session-131 kit's rule,
            eval/reports/session-131/g8run/runlines/g8_chain.py:st_split_batch: contiguous, cut at the chunk-text
            midpoint — the first k rows whose text reaches half the shard's characters; a half never splits again).
            The halves' input lines are the shard's own input LINES, byte for byte, in order; each half gets its own
            prompt (tc_fa_6_round4.prompt_text, the wave's pass and rubric copy), its own one-shard manifest
            <wave>-SP<nnn><a|b> naming the Opus rater (r11), and is then marked / dispatched / audited / model-audited
            as its own pass. Refused unless: the shard has no output in place; and EITHER (V2, r3-fold1) it holds two
            refused attempts moved aside (``<output>.aside-*``, two or more) and one re-dispatch on record, OR
            (--preemptive, r11's registered Opus-truncation response) passes/R11-TRUNCATION-STOP.json exists and the
            shard has nothing aside and no MARKED re-dispatch (a recorded, unmarked one is no attempt).
  bridge    the r11 bridge canary, on a THROWAWAY root: BRIDGE_N of the frozen r11 Fable-read L2 shards, chosen by
            sha256(BRIDGE_SEED \\x1f shard id) ascending, re-rendered as wave B2 (Opus) with their input lines
            byte-equal to the source shard's; records bridge.json (B2 shard -> L2 shard, input sha256).
  bridge-agree   REPORT-ONLY, after B2 is audited and model-audited: per arm (fa / en, from the main root's draw
            files), the input labels, Fable-vs-Opus verdict agreement, each rater's confirm share and added rows. The
            Fable bytes are bound to their audit record (the L2 wave audit or the pre-r11 re-dispatch's); the Opus
            bytes are read through the run script's read_wave. Never a verdict input.
  coverage  the V2 echo-coverage pre-check of one audited pass (p20's method): per shard, input labels echoed by an
            exact six-field key (multiset), orphan echoes and echo verdict words outside confirm / reject. Exit 2 on
            any shard short (a truncation or a broken echo = V2 for that shard). Counts only.
Counts only on stdout; never a chunk id, a label or any text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]
for _p in (_REPO, _REPO / "eval" / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import tc_fa_6_round4 as R4  # noqa: E402
import tc_fa_6_round14_run as RUN  # noqa: E402

BRIDGE_SEED = "tc-fa-6-r11|bridge"
BRIDGE_N = 4
TRUNCATION_STOP = "R11-TRUNCATION-STOP.json"
LABEL_FIELDS = RUN.LABEL_FIELDS


class HelperError(RuntimeError):
    pass


def _lines(path: Path) -> list[bytes]:
    return [x for x in Path(path).read_bytes().splitlines(keepends=True) if x.strip()]


def split_cut(lines: Sequence[bytes]) -> int:
    """The session-131 split point: the first k rows whose text reaches half the shard's characters (k < n)."""
    if len(lines) < 2:
        raise HelperError("a shard of one chunk cannot split")
    texts = [len(json.loads(x)["text"]) for x in lines]
    half = sum(texts) / 2
    acc, cut = 0, 1
    for i, n in enumerate(texts[:-1], 1):
        acc += n
        cut = i
        if acc >= half:
            break
    return cut


def split_shard(root: Path, wave: str, shard_id: str, *, preemptive: bool = False) -> list[Path]:
    root = RUN._require_local_only(Path(root).resolve())
    RUN.check_installed_agent(root / "passes" / "installed-types.json", RUN.AGENT_OPUS)
    man = RUN.check_manifest(root / "manifests" / f"{wave}.json")
    s = next((x for x in man["shards"] if x["shard_id"] == shard_id), None)
    if s is None or len(man["shards"]) < 2:
        raise HelperError(f"wave {wave}: no shard {shard_id} of a multi-shard wave")
    sp_path = root / "passes" / f"{wave}.split.json"
    split: dict[str, list[str]] = (
        json.loads(sp_path.read_text(encoding="utf-8")) if sp_path.is_file() else {}
    )
    if shard_id in split:
        raise HelperError(f"shard {shard_id} is already split (a half never splits again)")
    out = Path(s["output_path"])
    if out.exists():
        raise HelperError(f"{out.name} exists — move it aside first")
    asides = sorted(out.parent.glob(out.name + ".aside-*"))
    rd_path = root / "passes" / f"{wave}.redispatch.json"
    rd: dict[str, str] = (
        json.loads(rd_path.read_text(encoding="utf-8")) if rd_path.is_file() else {}
    )
    if preemptive:
        if not (root / "passes" / TRUNCATION_STOP).is_file():
            raise HelperError(
                f"--preemptive needs passes/{TRUNCATION_STOP} (r11's truncation stop)"
            )
        # r11 fold (review MAJOR-2): a re-dispatch RECORDED but never marked is no attempt (r11 records the Opus
        # re-dispatches before marking them).
        if asides or (shard_id in rd and (root / "passes" / f"{rd[shard_id]}.start.json").exists()):
            raise HelperError(f"shard {shard_id} was already attempted — the V2 path applies")
    elif len(asides) < 2 or shard_id not in rd:
        raise HelperError(
            f"shard {shard_id}: {len(asides)} refused attempt(s) aside and "
            f"{'a' if shard_id in rd else 'no'} re-dispatch on record — a V2 split needs two and one"
        )
    lines = _lines(Path(s["render_path"]))
    cut = split_cut(lines)
    p = RUN.WAVE_PASS[wave]
    rubric = Path(s["rubric_path"])
    n = int(shard_id[-3:])
    of = len(man["shards"])
    made: list[Path] = []
    plan = []
    for suffix, part in zip(RUN.SPLIT_SUFFIXES, (lines[:cut], lines[cut:]), strict=True):
        hsid = f"{shard_id}{suffix}"
        hp = f"{wave}-SP{n:03d}{suffix}"
        inp = Path(s["render_path"]).with_name(f"{hsid}.jsonl")
        hout = out.with_name(f"{hsid}.jsonl")
        prompt = Path(s["prompt_path"]).with_name(f"{hsid}.prompt.txt")
        mpath = root / "manifests" / f"{hp}.json"
        for f in (inp, hout, prompt, mpath):
            if f.exists():
                raise HelperError(f"{f.name} exists — never overwritten")
        plan.append((suffix, hsid, hp, part, inp, hout, prompt, mpath))
    for suffix, hsid, hp, part, inp, hout, prompt, mpath in plan:
        inp.write_bytes(b"".join(part))
        prompt.write_text(R4.prompt_text(p, rubric, inp, hout, shard=n, of=of), encoding="utf-8")
        rec = {
            "wave": hp,
            "shard_id": hsid,
            "split_of": shard_id,
            "agent": RUN.AGENT_OPUS,
            "prompt_path": str(prompt),
            "render_path": str(inp),
            "output_path": str(hout),
            "rubric_path": str(rubric),
            "units": len(part),
            "canaries": 0,
        }
        mpath.write_text(
            json.dumps(
                {"wave": hp, "rubric_sha256": man["rubric_sha256"], "shards": [rec]},
                indent=1,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        RUN.check_manifest(mpath)
        made.append(mpath)
        print(f"SPLIT {shard_id} half {suffix}: {len(part)} chunks -> pass {hp}")
    if b"".join(_lines(plan[0][4]) + _lines(plan[1][4])) != b"".join(lines):
        raise HelperError("the halves are not the shard's input")  # cannot happen; asserted
    split[shard_id] = [plan[0][2], plan[1][2]]
    sp_path.write_text(json.dumps(split, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return made


# --------------------------------------------------------------------------------------------- the bridge canary


def bridge_pick(fable_ids: Sequence[str], n: int = BRIDGE_N) -> list[str]:
    """BRIDGE_N shard ids of the frozen Fable list, by sha256(seed \\x1f id) ascending — fixed before any verdict."""
    return sorted(
        fable_ids, key=lambda sid: hashlib.sha256(f"{BRIDGE_SEED}\x1f{sid}".encode()).hexdigest()
    )[:n]


def render_bridge(main_root: Path, bridge_root: Path) -> Path:
    main_root = RUN._require_local_only(Path(main_root).resolve())
    bridge_root = RUN._require_local_only(Path(bridge_root).resolve())
    if (bridge_root / "bridge.json").exists():
        raise HelperError("bridge.json exists — never overwritten")
    man = {
        s["shard_id"]: s for s in RUN.check_manifest(main_root / "manifests" / "L2.json")["shards"]
    }
    pick = bridge_pick(sorted(RUN.r11_fable_list("L2")))
    shards = [[json.loads(x) for x in _lines(Path(man[sid]["render_path"]))] for sid in pick]
    mpath = RUN.render_wave(bridge_root, "B2", shards, agent=RUN.AGENT_OPUS)
    bman = json.loads(mpath.read_text(encoding="utf-8"))["shards"]
    rec = {}
    for b, sid in zip(bman, pick, strict=True):
        src = Path(man[sid]["render_path"]).read_bytes()
        if Path(b["render_path"]).read_bytes() != src:
            raise HelperError(f"bridge input {b['shard_id']} is not its source's bytes")
        rec[b["shard_id"]] = {"source": sid, "input_sha256": hashlib.sha256(src).hexdigest()}
    (bridge_root / "bridge.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"BRIDGE rendered {len(rec)} shards (wave B2, Opus)")
    return mpath


def _fable_bytes(main_root: Path, sid: str) -> bytes:
    """The Fable output of a frozen-list L2 shard, bound to its audit record's sha256."""
    if sid not in RUN.r11_fable_list("L2"):
        raise HelperError(f"{sid} is not on the frozen Fable list")
    rd_path = main_root / "passes" / "L2.redispatch.json"
    rd = json.loads(rd_path.read_text(encoding="utf-8")) if rd_path.is_file() else {}
    pass_name = rd.get(sid, "L2")
    audit = json.loads((main_root / "passes" / f"{pass_name}.audit.json").read_text("utf-8"))
    if not (audit.get("ok") is True or (audit.get("by_shard") or {}).get(sid) == "clean"):
        raise HelperError(f"{sid}: not clean in its audit {pass_name}")
    man = {
        s["shard_id"]: s
        for s in json.loads((main_root / "manifests" / "L2.json").read_text("utf-8"))["shards"]
    }
    raw = Path(man[sid]["output_path"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != audit.get("outputs", {}).get(sid):
        raise HelperError(f"{sid}: its bytes are not the audited bytes ({pass_name})")
    return raw


def _arms(main_root: Path) -> dict[str, str]:
    arm: dict[str, str] = {}
    for f in sorted((main_root / "draw").glob("*-*.jsonl")):
        if "chunk-claims" in f.name:
            continue
        a = f.stem.rsplit("-", 1)[1]
        for x in f.read_text(encoding="utf-8").splitlines():
            if x.strip():
                arm[str(json.loads(x)["chunk_id"])] = a
    return arm


def _verdicts(rows: Sequence[Mapping]) -> tuple[dict[tuple, str], Counter[str], int]:
    """first echo verdict per six-field key; added rows by chunk id; conflicting duplicate echoes."""
    v: dict[tuple, str] = {}
    added: Counter[str] = Counter()
    conflicts = 0
    for r in rows:
        if r.get("added") is True:
            added[str(r.get("chunk_id"))] += 1
            continue
        k = tuple(r.get(f) for f in LABEL_FIELDS)
        w = str(r.get("verdict"))
        if k in v and v[k] != w:
            conflicts += 1
        v.setdefault(k, w)
    return v, added, conflicts


def bridge_agree(main_root: Path, bridge_root: Path) -> dict[str, Any]:
    main_root = RUN._require_local_only(Path(main_root).resolve())
    bridge_root = RUN._require_local_only(Path(bridge_root).resolve())
    if not (main_root / "scores-fa.json").is_file():
        raise HelperError(
            "the bridge agreement is printed only after the scorer (scores-fa.json) — r11 (5)"
        )
    rec = json.loads((bridge_root / "bridge.json").read_text(encoding="utf-8"))
    opus = RUN.read_wave(bridge_root, "B2")
    arm = _arms(main_root)
    man = {
        s["shard_id"]: s
        for s in json.loads((bridge_root / "manifests" / "B2.json").read_text("utf-8"))["shards"]
    }
    tally: dict[str, Counter[str]] = {"fa": Counter(), "en": Counter()}
    for bsid, r in sorted(rec.items()):
        src = r["source"]
        inp = [json.loads(x) for x in _lines(Path(man[bsid]["render_path"]))]
        if (
            hashlib.sha256(Path(man[bsid]["render_path"]).read_bytes()).hexdigest()
            != r["input_sha256"]
        ):
            raise HelperError(f"{bsid}: its input moved")
        fab = [
            json.loads(x) for x in _fable_bytes(main_root, src).decode().splitlines() if x.strip()
        ]
        fv, fadd, fconf = _verdicts(fab)
        ov, oadd, oconf = _verdicts(opus[bsid])
        for row in inp:
            a = arm.get(str(row["chunk_id"]), "unknown")
            t = tally.setdefault(a, Counter())
            t["chunks"] += 1
            t["added_fable"] += fadd[str(row["chunk_id"])]
            t["added_opus"] += oadd[str(row["chunk_id"])]
            for lab in row["labels"]:
                k = tuple(lab[f] for f in LABEL_FIELDS)
                f_, o_ = fv.get(k, "missing"), ov.get(k, "missing")
                t["labels"] += 1
                t["agree"] += int(f_ == o_)
                t["confirm_fable"] += int(f_ == "confirm")
                t["confirm_opus"] += int(o_ == "confirm")
                t["missing_fable"] += int(f_ == "missing")
                t["missing_opus"] += int(o_ == "missing")
                t["fable_confirm_opus_reject"] += int(f_ == "confirm" and o_ == "reject")
                t["fable_reject_opus_confirm"] += int(f_ == "reject" and o_ == "confirm")
        tally.setdefault("all", Counter())
        tally["all"]["conflicting_echoes_fable"] += fconf
        tally["all"]["conflicting_echoes_opus"] += oconf
    out: dict[str, Any] = {}
    for a, t in sorted(tally.items()):
        n = t["labels"]
        line = dict(t)
        if n:
            line["agreement"] = round(t["agree"] / n, 4)
            line["confirm_share_fable"] = round(t["confirm_fable"] / n, 4)
            line["confirm_share_opus"] = round(t["confirm_opus"] / n, 4)
        out[a] = line
        print(f"BRIDGE REPORT-ONLY arm {a}: {json.dumps(line, sort_keys=True)}")
    return out


# --------------------------------------------------------------------------------------------- V2 coverage


def coverage(root: Path, pass_name: str) -> tuple[int, dict[str, Any]]:
    """The V2 echo-coverage pre-check of one audited pass (counts only)."""
    root = RUN._require_local_only(Path(root).resolve())
    start = json.loads((root / "passes" / f"{pass_name}.start.json").read_text("utf-8"))
    per: dict[str, dict[str, int]] = {}
    short = 0
    for s in start["shards"]:
        inp = [json.loads(x) for x in _lines(Path(s["render_path"]))]
        want = Counter(tuple(lab[f] for f in LABEL_FIELDS) for r in inp for lab in r["labels"])
        out = Path(s["output_path"])
        c = {
            "labels": sum(want.values()),
            "covered": 0,
            "orphan": 0,
            "bad_verdict": 0,
            "bad_json": 0,
        }
        if out.is_file():
            echo: Counter[tuple] = Counter()
            for x in out.read_text(encoding="utf-8").splitlines():
                if not x.strip():
                    continue
                try:
                    r = json.loads(x)
                except json.JSONDecodeError:
                    c["bad_json"] += 1
                    continue
                if r.get("added") is True:
                    continue
                k = tuple(r.get(f) for f in LABEL_FIELDS)
                c["orphan"] += int(k not in want)
                c["bad_verdict"] += int(r.get("verdict") not in ("confirm", "reject"))
                echo[k] += 1
            c["covered"] = sum(min(echo[k], v) for k, v in want.items())
        else:
            c["no_output"] = 1
        bad = c["covered"] < c["labels"] or c["orphan"] or c["bad_verdict"] or c["bad_json"]
        short += int(bool(bad) or "no_output" in c)
        per[s["shard_id"]] = c
    summary = {"pass": pass_name, "shards": len(per), "short": short}
    for sid, c in sorted(per.items()):
        print(f"COVERAGE {pass_name} {sid} {json.dumps(c, sort_keys=True)}")
    print(f"COVERAGE {'OK' if not short else 'SHORT'} {json.dumps(summary, sort_keys=True)}")
    return (0 if not short else 2), summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="step", required=True)
    sp = sub.add_parser("split")
    sp.add_argument("--root", type=Path, required=True)
    sp.add_argument("--wave", required=True)
    sp.add_argument("--shard", required=True)
    sp.add_argument("--preemptive", action="store_true")
    br = sub.add_parser("bridge")
    br.add_argument("--root", type=Path, required=True, help="the round's root (r14-r9)")
    br.add_argument("--bridge-root", type=Path, required=True)
    ba = sub.add_parser("bridge-agree")
    ba.add_argument("--root", type=Path, required=True)
    ba.add_argument("--bridge-root", type=Path, required=True)
    cv = sub.add_parser("coverage")
    cv.add_argument("--root", type=Path, required=True)
    cv.add_argument("--pass", dest="pass_name", required=True)
    a = ap.parse_args(argv)
    try:
        if a.step == "split":
            split_shard(a.root, a.wave, a.shard, preemptive=a.preemptive)
        elif a.step == "bridge":
            render_bridge(a.root, a.bridge_root)
        elif a.step == "bridge-agree":
            bridge_agree(a.root, a.bridge_root)
        elif a.step == "coverage":
            return coverage(a.root, a.pass_name)[0]
        return 0
    except (HelperError, RUN.RunError, ValueError) as exc:
        print(f"R11-ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
