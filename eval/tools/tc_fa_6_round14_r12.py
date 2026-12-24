#!/usr/bin/env python3
"""TC-FA-6 round 14 — the r12 tool (lane fa-read; PREREG-TC-FA-6 r12; controller decision D-448).

Kept OUTSIDE the pinned run script, scorer, kit and r11 helper (none of their bytes moves). No model, no network, no
database. Counts and verdict WORDS only on stdout; never a chunk id, a label or any text.

  p1          P1 (fa25-pilot-pass) RESTATED BY PASS (r12 change (1)): every wave the reading reads (L1A, L1B, R1A,
              R1B, L2, L3, R2, R3) is read through the run script's read_wave (audit, mark-bound agent, model record),
              and the rater of every shard's covering pass (its own mark: run script expected_agent) is tabled. The
              computed part holds when: every pass-1 shard (L1A, L1B, R1A, R1B) is Fable; the L2 shards read from
              Fable are EXACTLY the frozen r11 list and every other L2 shard is Opus; L3, R2 and R3 are all Opus; and
              the bridge canary's record (wave B2) is clean (audit ok, every shard's model ok). D-58's PASS on record is
              the hand-stated part. Exit 0 when the computed part holds, 2 otherwise.
  fable-only  REPORT-ONLY (r12 change (2)), AFTER the scorer (it reads <root>/score-run and scores-fa.json): the
              reading on the chunks every label decision of which is Fable's — the chunks of the 70 frozen Fable
              pass-2 shards (their input files) plus the chunks with no pass-1 union row (in no pass-2 shard) — with
              every pass-2 addition left out and pass 3 empty (pass 3 audited additions only, and was all Opus). Per
              cell: the shipped range rule (L.range_verdicts) at both arms on that subset, the floor the shipped
              MIN_CELL_N (150) in place of the decisive size (the subset is sub-decisive by construction, and no pool
              is formed: its arms are not equal-sized), and the must-fail grade G5 per cell (a cell whose G5 arm does
              not read FAIL reads NO READING). Then the DISAGREEMENT rule (r12 change (3)) against the full reading's
              per-cell words. Writes <root>/fable-only.json; never touches score-run or scores-fa.json.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import shutil
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]
for _p in (_REPO, _REPO / "eval" / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import lang_spot_check as L  # noqa: E402
import tc_fa_6_round14_r11 as H11  # noqa: E402
import tc_fa_6_round14_run as RUN  # noqa: E402
import tc_fa_6_score as T  # noqa: E402

PASS1_WAVES = ("L1A", "L1B", "R1A", "R1B")
LATER_WAVES = ("L2", "L3", "R2", "R3")
BRIDGE_WAVE = "B2"
BRIDGE_N = H11.BRIDGE_N
#: The Fable-only reading's per-cell floor: the SHIPPED floor (lang_spot_check.MIN_CELL_N), never a number fitted to
#: the subset (EVAL.29). The decisive size (350) is not reachable on the subset by construction.
FABLE_ONLY_FLOOR = L.MIN_CELL_N
#: The must-fail grade of the Fable-only reading (the scorer's MUST_FAIL_GRADES).
MUST_FAIL = T.MUST_FAIL_GRADES
#: r12 change (2): the chunks with NO pass-1 union row (in no pass-2 shard; every label decision on them is pass 1's,
#: Fable's) enter the subset at the frozen shards' own share of the union chunks, by a seeded hash of the chunk id, so the
#: subset keeps their share of each arm in expectation (taking all of them, or none, would move each arm's share of
#: label-less chunks — unequally between the arms — and so its precision). Mechanism only: the seed is fixed here and
#: the share is a count of shards' chunks, read from no label or outcome.
NO_UNION_SEED = "tc-fa-6-r12|fable-only|no-union-row"
FABLE_ONLY_DIR = "fable-only-run"
FABLE_ONLY_FILE = "fable-only.json"

#: r12 change (3): the DISAGREEMENT rule, total over every pair of cell words. Full-reading words: PASS, FAIL,
#: INCONCLUSIVE, UNDER_POWERED. Fable-only words: the same plus NO READING (its G5 arm not FAIL). NOT CLEAR when the two
#: readings point OPPOSITE ways (one PASS, the other FAIL, either way round), and when the full reading is PASS and the
#: Fable-only reading is anything but PASS (it does not support the one verdict that moves the switch: p26 shows this
#: costs P <= 0.001 at parity). Any other difference is DIFFER, printed and relayed beside the verdict, never NOT CLEAR.
WORDS_FULL = ("PASS", "FAIL", "INCONCLUSIVE", "UNDER_POWERED")
WORDS_FABLE = ("PASS", "FAIL", "INCONCLUSIVE", "UNDER_POWERED", "NO READING")


class R12Error(RuntimeError):
    pass


def disagreement_outcome(full: str, fable: str) -> str:
    """AGREE (same word); NOT CLEAR (PASS against FAIL either way round, or a full PASS the Fable-only reading does
    not read PASS); DIFFER (any other difference)."""
    if full not in WORDS_FULL:
        raise R12Error(f"full-reading cell word {full!r} is not one of {WORDS_FULL}")
    if fable not in WORDS_FABLE:
        raise R12Error(f"Fable-only cell word {fable!r} is not one of {WORDS_FABLE}")
    if full == fable:
        return "AGREE"
    if {full, fable} == {"PASS", "FAIL"} or full == "PASS":
        return "NOT CLEAR"
    return "DIFFER"


def full_cell_words(scores: Mapping[str, Any]) -> dict[str, str]:
    """The full reading's word per drawn cell: its own unit's word, or the pooled residual's for a member."""
    units: Mapping[str, str] = scores["units"]
    members = set(scores["residual"]["members"])
    out: dict[str, str] = {}
    for st, word in sorted(scores["cells"].items()):
        if st in units:
            out[st] = units[st]
        elif st in members:
            out[st] = units.get(T.RESIDUAL, "UNDER_POWERED")
        else:
            out[st] = word
    return out


# ------------------------------------------------------------------------------------------------ P1 by pass


def _covering(root: Path, wave: str) -> dict[str, list[str]]:
    """{shard id: the pass(es) its output is read from} — the run script's read_wave rule (re-dispatch, split)."""
    man = json.loads((root / "manifests" / f"{wave}.json").read_text(encoding="utf-8"))
    rd_p, sp_p = root / "passes" / f"{wave}.redispatch.json", root / "passes" / f"{wave}.split.json"
    rd = json.loads(rd_p.read_text(encoding="utf-8")) if rd_p.is_file() else {}
    sp = json.loads(sp_p.read_text(encoding="utf-8")) if sp_p.is_file() else {}
    out: dict[str, list[str]] = {}
    for s in man["shards"]:
        sid = s["shard_id"]
        out[sid] = list(sp[sid]) if sid in sp else [rd.get(sid, wave)]
    return out


def p1_by_pass(root: Path, bridge_root: Path | None) -> tuple[bool, dict[str, Any]]:
    """The computed part of P1 restated by pass (module docstring). Returns (holds, record)."""
    root = Path(root)
    rec: dict[str, Any] = {"waves": {}, "failures": []}
    for wave in PASS1_WAVES + LATER_WAVES:
        try:
            RUN.read_wave(
                root, wave
            )  # audit + mark-bound agent + model record of every covering pass
        except (RUN.RunError, FileNotFoundError) as exc:
            rec["failures"].append(f"{wave}: read_wave refused: {exc}")
            continue
        raters: dict[str, set[str]] = {}
        for sid, passes in _covering(root, wave).items():
            raters[sid] = {RUN.expected_agent(root, p) for p in passes}
        tally = Counter(
            "fable" if a == {RUN.AGENT} else "opus" if a == {RUN.AGENT_OPUS} else "mixed"
            for a in raters.values()
        )
        rec["waves"][wave] = dict(sorted(tally.items()))
        fable = {sid for sid, a in raters.items() if a == {RUN.AGENT}}
        if wave in PASS1_WAVES and fable != set(raters):
            rec["failures"].append(f"{wave}: {len(set(raters) - fable)} pass-1 shard(s) not Fable")
        if wave == "L2":
            frozen = RUN.r11_fable_list("L2")
            if frozenset(fable) != frozen:
                rec["failures"].append(
                    f"L2: Fable-read shards {len(fable)} are not the frozen {len(frozen)}"
                )
            if tally.get("mixed"):
                rec["failures"].append(
                    f"L2: {tally['mixed']} shard(s) read from passes of both raters"
                )
        if wave in ("L3", "R2", "R3") and any(a != {RUN.AGENT_OPUS} for a in raters.values()):
            rec["failures"].append(f"{wave}: not every shard is Opus")
    if bridge_root is None:
        rec["failures"].append("bridge: no bridge root given")
    else:
        rec["bridge"] = _bridge_record(Path(bridge_root), rec["failures"])
    return (not rec["failures"]), rec


def _bridge_record(broot: Path, failures: list[str]) -> dict[str, Any]:
    """The bridge canary's record (review MINOR-3): the root is local-only; the B2 manifest and mark name BRIDGE_N
    shards, every one the Opus rater; the mark is at or after the r11 cutoff (run script expected_agent); the audit is
    ok and holds an output for every shard; the model record is bound to the mark and 'ok' on every shard."""
    try:
        RUN._require_local_only(broot)
    except RUN.RunError as exc:
        failures.append(f"bridge: {exc}")
        return {}
    ap, mp = (
        broot / "passes" / f"{BRIDGE_WAVE}.audit.json",
        broot / "passes" / f"{BRIDGE_WAVE}.models.json",
    )
    sp, man_p = (
        broot / "passes" / f"{BRIDGE_WAVE}.start.json",
        broot / "manifests" / f"{BRIDGE_WAVE}.json",
    )
    if not all(p.is_file() for p in (ap, mp, sp, man_p)):
        failures.append("bridge: no B2 manifest / mark / audit / model record")
        return {}
    audit = json.loads(ap.read_text(encoding="utf-8"))
    models = json.loads(mp.read_text(encoding="utf-8"))
    mark = json.loads(sp.read_text(encoding="utf-8"))
    man = json.loads(man_p.read_text(encoding="utf-8"))["shards"]
    sids = {s["shard_id"] for s in man}
    by = models.get("by_shard") or {}
    marked = {s.get("shard_id"): s.get("agent") for s in mark.get("shards", [])}
    out = {
        "audit_ok": bool(audit.get("ok")),
        "shards": len(by),
        "model_ok": sum(1 for v in by.values() if v == "ok"),
    }
    ok = (
        out["audit_ok"]
        and len(sids) == BRIDGE_N
        and set(by) == sids
        and out["model_ok"] == BRIDGE_N
        and set(audit.get("outputs") or {}) == sids
        and all(s.get("agent") == RUN.AGENT_OPUS for s in man)
        and set(marked) == sids
        and all(a == RUN.AGENT_OPUS for a in marked.values())
        and models.get("mark_start") == mark.get("start")
        and RUN.expected_agent(broot, BRIDGE_WAVE) == RUN.AGENT_OPUS
    )
    if not ok:
        failures.append(f"bridge: B2 not clean {out}")
    return out


# ------------------------------------------------------------------------------------------- the Fable-only reading


def _rows(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text("utf-8").splitlines() if x.strip()]


def _w(p: Path, rows: Sequence[Mapping]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")


def seeded_take(chunk_id: str, share: float) -> bool:
    """True when the chunk's seeded position (sha256 of NO_UNION_SEED \\x1f chunk id, first 16 hex digits, as a
    fraction of 16**16) is below ``share``."""
    h = hashlib.sha256(f"{NO_UNION_SEED}\x1f{chunk_id}".encode()).hexdigest()[:16]
    return int(h, 16) / float(16**16) < share


def fable_only_chunks(root: Path) -> tuple[set[str], dict[str, Any]]:
    """The chunk set of the Fable-only reading: the frozen Fable L2 shards' INPUT chunks + the pool chunks with no
    pass-1 union row (in no pass-2 shard) taken by :func:`seeded_take` at the frozen shards' share of the union's
    chunks. Refuses when the two overlap or a frozen shard is not in the manifest."""
    root = Path(root)
    frozen = RUN.r11_fable_list("L2")
    man = {
        s["shard_id"]: s
        for s in json.loads((root / "manifests" / "L2.json").read_text(encoding="utf-8"))["shards"]
    }
    missing = sorted(frozen - set(man))
    if missing:
        raise R12Error(f"{len(missing)} frozen shard(s) not in the L2 manifest")
    fz: set[str] = set()
    for sid in sorted(frozen):
        fz |= {str(r["chunk_id"]) for r in _rows(Path(man[sid]["render_path"]))}
    pool = {str(r["chunk_id"]) for r in _rows(root / "pool.jsonl")}
    union = {str(r["chunk_id"]) for r in _rows(root / "pass1-L" / "union.jsonl")}
    no_union = pool - union
    if fz & no_union:
        raise R12Error("a frozen-shard chunk has no union row")
    if not fz <= pool:
        raise R12Error("a frozen-shard chunk is not in the lane pool")
    share = len(fz) / len(union) if union else 0.0
    taken = {c for c in no_union if seeded_take(c, share)}
    parts = {
        "frozen_shards": len(frozen),
        "frozen_chunks": len(fz),
        "union_chunks": len(union),
        "share": round(share, 6),
        "no_union_chunks": len(no_union),
        "no_union_taken": len(taken),
        "pool": len(pool),
        "no_union_ids": no_union,
        "no_union_taken_ids": taken,
    }
    return fz | taken, parts


def build_fable_only_run(root: Path) -> Path:
    """<root>/fable-only-run from <root>/score-run (the scored bytes): the four sample / claims files and the pass-1
    union filtered to the subset; pass 2 = the frozen shards' files with every ``added`` row removed; pass 3 empty."""
    root = Path(root)
    run = root / "score-run"
    if not (run / "sample.jsonl").is_file():
        raise R12Error(f"{run}: no score-run (the scorer runs first)")
    out = root / FABLE_ONLY_DIR
    if out.exists():
        raise R12Error(f"{out} exists — never overwritten")
    subset, _ = fable_only_chunks(root)
    for name in (
        "sample.jsonl",
        "parity-en.jsonl",
        "chunk-claims.jsonl",
        "parity-chunk-claims.jsonl",
    ):
        _w(out / name, [r for r in _rows(run / name) if str(r["chunk_id"]) in subset])
    for f in sorted(run.glob("lane-pool*.jsonl")):
        shutil.copyfile(f, out / f.name)
    _w(
        out / "pass1" / "union.jsonl",
        [r for r in _rows(run / "pass1" / "union.jsonl") if str(r["chunk_id"]) in subset],
    )
    for sid in sorted(RUN.r11_fable_list("L2")):
        rows = _rows(run / "pass2" / f"{sid}.jsonl")
        if any(str(r["chunk_id"]) not in subset for r in rows):
            raise R12Error(f"pass-2 file of frozen shard {sid} names a chunk outside the subset")
        _w(out / "pass2" / f"{sid}.jsonl", [r for r in rows if not r.get("added")])
    (out / "pass3").mkdir(parents=True, exist_ok=True)
    return out


def cell_reading(
    target: L.ArmScore,
    control: L.ArmScore,
    bad: Mapping[str, L.ArmScore],
    *,
    recall_only_delta: float | None,
    floor: int = FABLE_ONLY_FLOOR,
) -> dict[str, Any]:
    """ONE cell of the Fable-only reading: the shipped range rule on the cell alone (no pool), UNDER_POWERED below
    ``floor`` sampled claims at either arm, NO READING when a must-fail grade's arm does not read FAIL."""

    def word(t: L.ArmScore) -> str:
        if min(t.lower.n_claims, control.lower.n_claims) < floor:
            return "UNDER_POWERED"
        return L.range_verdicts(
            language="fa",
            per_cell={"cell": t},
            control={"cell": control},
            eval_run_id="tc-fa-6-r12-fable-only",
            recall_only_delta=recall_only_delta,
        )["verdict"]["cell"]

    w = word(target)
    graded = {g: word(a) for g, a in sorted(bad.items())}
    blind = w != "UNDER_POWERED" and any(graded.get(g) != "FAIL" for g in MUST_FAIL)
    return {
        "word": "NO READING" if blind else w,
        "shipped_word": w,
        "known_bad": graded,
        "n_claims": {"target": target.lower.n_claims, "control": control.lower.n_claims},
        "n_silver": {"target": target.lower.n_silver, "control": control.lower.n_silver},
        "readings": {
            "target": {e: dataclasses.asdict(target.end(e)) for e in L.ENDS},
            "control": {e: dataclasses.asdict(control.end(e)) for e in L.ENDS},
        },
    }


def fable_only_reading(
    cells: Mapping[str, T.Cell], *, recall_only_delta: float | None, floor: int = FABLE_ONLY_FLOOR
) -> dict[str, dict[str, Any]]:
    cache: dict = {}
    out: dict[str, dict[str, Any]] = {}
    for st, c in sorted(cells.items()):
        target = T._arm(c, c.sample, c.claims, cache)
        control = T._arm(c, c.parity, c.parity_claims, cache)
        bad = {}
        for g in MUST_FAIL:
            s2, c2 = T.degrade(c.sample, c.claims, grade=g)
            bad[g] = T._arm(c, s2, c2, cache)
        kinds = {
            arm: dict(sorted(Counter(str(r.kind) for r in rows).items()))
            for arm, rows in (("target", c.sample), ("control", c.parity))
        }
        out[st] = {
            **cell_reading(target, control, bad, recall_only_delta=recall_only_delta, floor=floor),
            "kinds": kinds,
        }
    return out


def fable_only(root: Path) -> dict[str, Any]:
    """The whole r12 report-only step (after the scorer): build the subset run, read it, apply the rule."""
    root = Path(root)
    scores = json.loads((root / "scores-fa.json").read_text(encoding="utf-8"))
    dest = root / FABLE_ONLY_FILE
    if dest.exists():
        raise R12Error(f"{dest} exists — never overwritten")
    run = build_fable_only_run(root)
    _, parts = fable_only_chunks(root)
    cells = T.load_run_dir(run)
    reading = fable_only_reading(cells, recall_only_delta=scores["recall_only_delta"])
    full = full_cell_words(scores)
    rule = {
        st: {
            "full": full[st],
            "fable_only": reading[st]["word"],
            "outcome": disagreement_outcome(full[st], reading[st]["word"]),
        }
        for st in sorted(full)
        if st in reading
    }
    missing = sorted(set(full) - set(reading))
    for st in (
        missing
    ):  # review MINOR-4: a drawn cell with no subset chunk reads NO READING, never skipped
        rule[st] = {
            "full": full[st],
            "fable_only": "NO READING",
            "outcome": disagreement_outcome(full[st], "NO READING"),
        }
    rec = {
        "report_only": True,
        "rule": "PREREG-TC-FA-6 r12 changes (2) and (3)",
        "floor": FABLE_ONLY_FLOOR,
        "must_fail": list(MUST_FAIL),
        "subset": {k: v for k, v in parts.items() if not k.endswith("_ids")},
        "cells": reading,
        "disagreement": rule,
        "cells_missing_from_subset": missing,
        "not_clear": sorted(st for st, r in rule.items() if r["outcome"] == "NOT CLEAR"),
        "language_verdict_unchanged": scores["language_verdict"]["verdict"],
    }
    dest.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="step", required=True)
    p1 = sub.add_parser("p1")
    p1.add_argument("--root", type=Path, required=True)
    p1.add_argument("--bridge-root", type=Path, required=True)
    fo = sub.add_parser("fable-only")
    fo.add_argument("--root", type=Path, required=True)
    a = ap.parse_args(argv)
    root = RUN._require_local_only(Path(a.root).resolve())
    if a.step == "p1":
        RUN.assert_in_process_tree(RUN._tree(root))
        ok, rec = p1_by_pass(root, a.bridge_root)
        for wave, tally in rec["waves"].items():
            print(f"R12 P1 wave {wave} shards by rater {json.dumps(tally, sort_keys=True)}")
        if "bridge" in rec:
            print(f"R12 P1 bridge {json.dumps(rec['bridge'], sort_keys=True)}")
        for f in rec["failures"]:
            print(f"R12 P1 FAILURE {f}")
        print(f"R12 P1 COMPUTED {'HOLDS' if ok else 'DOES NOT HOLD'}")
        return 0 if ok else 2
    RUN.assert_in_process_tree(RUN._tree(root))
    rec = fable_only(root)
    s = rec["subset"]
    print(
        f"R12 FABLE-ONLY (report-only) subset {s['frozen_chunks']} frozen-shard + {s['no_union_taken']} of "
        f"{s['no_union_chunks']} no-union-row chunks (share {s['share']}) of {s['pool']}; floor {rec['floor']}; "
        "pass-2 additions and pass 3 left out"
    )
    for st, c in sorted(rec["cells"].items()):
        print(
            f"R12 FABLE-ONLY cell={st} word {c['word']} (shipped {c['shipped_word']}; G5 {c['known_bad'].get('G5')}) "
            f"n {json.dumps(c['n_claims'], sort_keys=True)} silver {json.dumps(c['n_silver'], sort_keys=True)} "
            f"kinds {json.dumps(c['kinds'], sort_keys=True)}"
        )
    for st, r in sorted(rec["disagreement"].items()):
        print(
            f"R12 DISAGREEMENT cell={st} full {r['full']} fable_only {r['fable_only']} -> {r['outcome']}"
        )
    print(
        f"R12 NOT CLEAR cells {rec['not_clear']} (missing from subset {rec['cells_missing_from_subset']}); "
        f"the language verdict is unchanged: {rec['language_verdict_unchanged']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
