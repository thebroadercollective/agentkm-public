"""Codesplit Row 4 (session 130, lane CSBUILD; PLAN eval/reports/session-130/card3/PLAN-r5.txt sections 2.2-2.8 and Row 4): the
ZERO-CALL scoring composer that runs the pinned scorer (eval/tools/score_row3.py) and relay (eval/tools/relay_row3.py) in the
PRE-REGISTERED order and writes the Row 4 word. No DB, no model, no network; reads frozen captures + the labelled pack.

``noise-gate``  PLAN-r5 2.3, the COST stop read after the three replicate legs (AA, AA_CAP, AA_BLD) on the AUTHORED gold:
                f_rep(whole) = max(#(AA_CAP != AA), #(AA_BLD != AA)) over the 0/1 hits; STOP iff f_rep > floor(0.08 n)
                (exit 20 -> NO READING relayed, no lever leg runs); else GO-ON (exit 0).
``slice``       PLAN-r5 2.4: the re-run slice, the 63 questions with the smallest sha256(f"{seed}|{qid}") (seed pinned in
                PREREG-A), written as a local-only queries file; prints the members' class counts.
``score``       after PREREG-B: (1) the labelled pack's sha256 must equal PREREG-B's ``labelled_pack_sha256``; (2) every head-12
                chunk of every VERDICT-BEARING leg (AA, AA_CAP, AA_BLD, ON, KW0 and the slice's SLICE_AA / SLICE_ON on their
                questions) carries an exact-span judgment (PLAN-r5 L4: an unjudged head chunk would read as a miss) — else
                REFUSED (exit 30) before the scorer reads; (3) KW0 scored as the LEVER first (roles AA, AA_CAP, AA_BLD, X = KW0,
                KW0 = KW0; --kw0 role --kw0-movable pack) and its output WRITTEN (fsync) BEFORE (4) the ON contrast is computed
                (X = ON); (5) the slice re-score (AA and ON substituted by their re-captures on the slice's questions);
                (6) the registered SECONDARY scorer (--overlap strict50) on ON, report-only; (7) the report-only legs KW1 /
                KW2 / T128 / OFF as X, LOWER BOUNDS with their unlabelled head-chunk count (option B); (8) the relay over every
                verdict output (the C4 P(same) at the implied noise + the MINOR-A RELAY-KW0 line).
                THE WORD (C0 / R-130-8): KW0-first word != FAIL -> NO READING ("the instrument could not see the lever's
                known-worse on the real pack"); else ON's NO READING -> NO READING; else a slice word != ON's -> NO READING
                ("the re-run slice did not repeat"); else ON's word. PASS -> relay NOT-WORSE + recommend fence_split ON;
                FAIL -> relay WORSE + recommend keeping it OFF; NO READING -> fence_split stays OFF (R-130-8) + the gate that
                stopped it. No reading switches the lever: the owner rules (R-127-8).
FALL-OPENS (lane CSFLAG, PREREG-A B16; CLAUDE.md D-IMPL-322 D-10): a question whose capture row carries a RECORDED keyword
fall-open flag (cs3_capture.FALL_OPEN_FLAGS) is KEPT and named in the replicate (noise-gate), ON, slice, secondary and
report-only runs AND the KW0-first run (score_row3 --fall-open primary; the in-rule KW0 validity set keeps it too — owner
R-130-21 "Keep all 630": PLAN-r6 2.2b's registered population). A flag outside the allow-list refuses (exit 30).
Exit codes (score): 0 PASS | 10 FAIL | 20 NO READING | 30 refused. Counts only (no qid, no text, no label id).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

Q_STOP = 0.08
VERDICT_LEGS = ("AA", "AA_CAP", "AA_BLD", "ON", "KW0")
SLICE_LEGS = ("SLICE_AA", "SLICE_ON")
REPORT_ONLY = ("KW1", "KW2", "T128", "OFF")
SLICE_N = 63
WORD_EXIT = {"PASS": 0, "FAIL": 10, "NO READING": 20}
C0 = {
    "PASS": "relay NOT-WORSE with the ledger; recommend fence_split ON (R-122-34) — the owner rules (R-127-8)",
    "FAIL": "relay WORSE with the per-class nets; recommend keeping fence_split OFF (lever code stays) — the owner rules",
    "NO READING": "fence_split stays OFF (R-130-8); relay the gate that stopped it, the reason and the fix options",
}


class Row4Refused(RuntimeError):
    """A pre-condition of the scoring does not hold; nothing was scored."""


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def slice_members(qids: Sequence[str], *, seed: int, n: int = SLICE_N) -> list[str]:
    return sorted(
        sorted(qids, key=lambda q: hashlib.sha256(f"{seed}|{q}".encode()).hexdigest())[:n]
    )


def _hits(pack: Mapping[str, Mapping[str, Any]], path: Path, arm: str) -> dict[str, int]:
    import score_row3 as S

    cap = S.load_capture(str(path), arm)
    return {
        q: S.hit(pack[q], S.head12(q, arm, rec, chunks, frozenset()), chunks)
        for q, (rec, chunks) in cap.items()
        if q in pack and S.units(pack[q])
    }


def noise_gate(pack_path: Path, captures: Mapping[str, Path], arm: str) -> dict[str, Any]:
    pack = {str(r["id"]): r for r in _jsonl(pack_path)}
    h = {r: _hits(pack, captures[r], arm) for r in ("AA", "AA_CAP", "AA_BLD")}
    qs = sorted(set(h["AA"]) & set(h["AA_CAP"]) & set(h["AA_BLD"]))
    f_rep = max(
        sum(h["AA_CAP"][q] != h["AA"][q] for q in qs), sum(h["AA_BLD"][q] != h["AA"][q] for q in qs)
    )
    thr = math.floor(Q_STOP * len(qs))
    # lane CSFLAG (B16): the replicate contrasts estimate noise on the SHIPPED configuration, so they KEEP the recorded
    # keyword fall-opens (identical frozen terms in every leg) and NAME them; an unknown flag refuses (exit 30)
    fo = fall_open_counts({r: captures[r] for r in ("AA", "AA_CAP", "AA_BLD")}, set(qs))
    return {
        "n": len(qs),
        "f_rep": f_rep,
        "threshold": thr,
        "word": "STOP" if f_rep > thr else "GO-ON",
        "fall_open_kept": fo,
    }


def fall_open_counts(captures: Mapping[str, Path], qids: set[str] | None = None) -> dict[str, int]:
    """leg -> the count of its questions (inside ``qids`` when given) carrying a RECORDED keyword fall-open flag
    (score_row3.fall_open_qids); a flag outside the allow-list REFUSES the scoring (Row4Refused, exit 30)."""
    import score_row3 as S

    out: dict[str, int] = {}
    for leg, path in captures.items():
        try:
            got = S.fall_open_qids(str(path))
        except SystemExit as exc:
            raise Row4Refused(f"leg {leg}: {exc}") from exc
        out[leg] = len(got if qids is None else got & qids)
    return out


def unlabelled_heads(
    pack: Mapping[str, Mapping[str, Any]], path: Path, arm: str, qids: set[str] | None = None
) -> int:
    """(question, head-12 chunk) pairs with no exact-span judgment (an unjudged chunk reads as a miss — PLAN-r5 L4)."""
    import score_row3 as S

    n = 0
    for q, (rec, chunks) in S.load_capture(str(path), arm).items():
        if q not in pack or (qids is not None and q not in qids):
            continue
        judged = {
            (str(j.get("doc")), int(j["char_start"]), int(j["char_end"]))
            for j in pack[q].get("judgments", [])
        }
        for c in S.head12(q, arm, rec, chunks, frozenset()):
            ch = chunks[c]
            n += (str(ch.get("doc")), int(ch["char_start"]), int(ch["char_end"])) not in judged
    return n


#: the rule each recorded mode applied, as final.txt states it (OI-661: the s130 line was a constant that said "excluded on
#: either arm in KW0-first" for a run that recorded mode primary)
FALL_OPEN_PHRASE = {
    "primary": "kept + named (mode primary; owner R-130-21)",
    "control": "excluded on either arm's recorded flag (mode control; D-IMPL-322 D-10)",
}
FALL_OPEN_ABSENT = "not applied (no FALL-OPEN mode line)"
KW0_FALL_OPEN_MODES = ("primary", "control")


def recorded_fall_open_mode(lines: Sequence[str]) -> str | None:
    """The mode a score_row3 run RECORDED (its single ``FALL-OPEN mode <m> (...)`` header line), None when it printed none
    (mode off). Two header lines in one output refuse (Row4Refused): the record would be ambiguous."""
    got = [
        ln.split()[2] for ln in lines if ln.startswith("FALL-OPEN mode ") and len(ln.split()) > 2
    ]
    if len(got) > 1:
        raise Row4Refused(f"two FALL-OPEN mode lines in one scorer output: {got}")
    return got[0] if got else None


def fall_open_mode_summary(modes: Mapping[str, str | None]) -> str:
    """``run -> recorded mode`` as one clause per mode, runs in their scoring order: "<rule> in <run> / <run>; ..."."""
    groups: dict[str | None, list[str]] = {}
    for run, mode in modes.items():
        if mode is not None and mode not in FALL_OPEN_PHRASE:
            # Fable r661 r1 NIT-2: a mode without a stated rule would print into the owner-facing line unexplained
            raise Row4Refused(f"run {run}: recorded fall-open mode {mode!r} has no stated rule")
        groups.setdefault(mode, []).append(run)
    return "; ".join(
        f"{FALL_OPEN_ABSENT if mode is None else FALL_OPEN_PHRASE[mode]} in {' / '.join(runs)}"
        for mode, runs in groups.items()
    )


def _merged(base: Path, sub: Path, out: Path) -> Path:
    """``base``'s capture rows with the slice re-capture's rows substituted on the slice's questions."""
    subs = {str(r["qid"]): r for r in _jsonl(sub)}
    rows = [subs.get(str(r["qid"]), r) for r in _jsonl(base)]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    return out


def _run_scorer(argv: list[str], path: Path) -> tuple[str, list[str]]:
    """One score_row3 run; its lines are WRITTEN and fsynced before the caller computes anything else."""
    import score_row3 as S

    word, lines = S.score(S.parser().parse_args(argv))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return word, lines


def _argv(
    pack: Path,
    families: Path | None,
    roles: Mapping[str, Path],
    arm: str,
    label: str,
    *extra: str,
    fall_open: str = "primary",
) -> list[str]:
    """``fall_open`` (lane CSFLAG, B16): ``primary`` (keep + name) for EVERY Row 4 run, the KW0-first run included (owner
    R-130-21); ``control`` (D-IMPL-322 D-10 either-arm exclusion) remains a score_row3 mode Row 4 does not use."""
    a = ["--pack", str(pack)]
    if families:
        a += ["--pool", str(families)]
    for role, p in roles.items():
        a += ["--role", f"{role}={p}:{arm}"]
    return a + [
        "--kw0",
        "role",
        "--kw0-movable",
        "pack",
        "--fall-open",
        fall_open,
        "--label",
        label,
        *extra,
    ]


def score_row4(
    *,
    pack: Path,
    captures: Mapping[str, Path],
    arm: str,
    families: Path | None,
    prereg_b: Path,
    run: str,
    out_dir: Path,
    kw0_fall_open: str = "primary",
) -> dict[str, Any]:
    """``kw0_fall_open``: the KW0-first run's score_row3 --fall-open mode — ``primary`` for Row 4 (owner R-130-21; the
    runline passes nothing else); ``control`` exists so the final.txt wording is shown to follow the RECORDED mode."""
    import relay_row3 as RL

    if kw0_fall_open not in KW0_FALL_OPEN_MODES:
        raise Row4Refused(f"kw0_fall_open {kw0_fall_open!r} not in {KW0_FALL_OPEN_MODES}")

    missing = [leg for leg in (*VERDICT_LEGS, *SLICE_LEGS) if leg not in captures]
    if missing:
        raise Row4Refused(f"missing verdict-bearing captures {missing}")
    if families is None or not Path(families).is_file():
        raise Row4Refused(
            "PREREG-A registers the family_collapsed population: pass --families (the translation-family map); without it"
            " the second population would silently equal the whole"
        )
    fam: dict[str, str] = {}
    for r in _jsonl(Path(families)):
        mem = sorted(str(q) for q in (r.get("member_qids") or []))
        for q in mem:
            fam.setdefault(q, mem[0])
    rec = json.loads(Path(prereg_b).read_text(encoding="utf-8"))
    if rec.get("labelled_pack_sha256") != _sha(pack):
        raise Row4Refused(
            "PREREG-B does not name these labelled-pack bytes: no scoring before PREREG-B"
        )
    items = {str(r["id"]): r for r in _jsonl(pack)}
    n_fam = len({fam.get(q, q) for q in items})
    # NIT-4 (Fable csbuild r1): a SPARSE map silently nears "whole" — print how many questions sit in a family of >= 2
    sizes = Counter(fam.get(q, q) for q in items)
    coverage = sum(1 for q in items if sizes[fam.get(q, q)] >= 2)
    sl = {str(r["qid"]) for r in _jsonl(captures["SLICE_AA"])}
    gaps = {leg: unlabelled_heads(items, captures[leg], arm) for leg in VERDICT_LEGS}
    gaps.update({leg: unlabelled_heads(items, captures[leg], arm, sl) for leg in SLICE_LEGS})
    if any(gaps.values()):
        raise Row4Refused(
            f"unlabelled head-12 chunks on verdict-bearing legs (PREREG-B incomplete): {gaps}"
        )
    # lane CSFLAG (B16): every capture's flags are checked against the fall-open allow-list BEFORE the scorer reads
    fall_open = fall_open_counts(captures, set(items))
    out_dir = Path(out_dir)
    base = {"AA": captures["AA"], "AA_CAP": captures["AA_CAP"], "AA_BLD": captures["AA_BLD"]}
    # (3) KW0 FIRST — written before the ON contrast exists. Owner R-130-21 ("Keep all 630"): run on the population PLAN-r6
    # 2.2b registered (n 630), fall-opens KEPT and NAMED (``primary``) — the keyword slot is identical in both arms, so the
    # D-10 either-arm exclusion has no ground here; ``control`` stays available in score_row3 and is not used by Row 4
    w_kw0, l_kw0 = _run_scorer(
        _argv(
            pack,
            families,
            {**base, "X": captures["KW0"], "KW0": captures["KW0"]},
            arm,
            f"{run}:kw0-first",
            fall_open=kw0_fall_open,
        ),
        out_dir / "kw0-first.out",
    )
    # OI-661: final.txt states the fall-open rule each run RECORDED, read back from its own output
    fo_modes: dict[str, str | None] = {"KW0-first": recorded_fall_open_mode(l_kw0)}
    # (4) ON
    on_roles = {**base, "X": captures["ON"], "KW0": captures["KW0"]}
    w_on, l_on = _run_scorer(_argv(pack, families, on_roles, arm, f"{run}:on"), out_dir / "on.out")
    fo_modes["ON"] = recorded_fall_open_mode(l_on)
    # (5) the slice re-score
    lo = out_dir / "local-only"
    s_aa = _merged(captures["AA"], captures["SLICE_AA"], lo / "slice-merged-AA.jsonl")
    s_on = _merged(captures["ON"], captures["SLICE_ON"], lo / "slice-merged-ON.jsonl")
    w_sl, l_sl = _run_scorer(
        _argv(
            pack,
            families,
            {**base, "AA": s_aa, "X": s_on, "KW0": captures["KW0"]},
            arm,
            f"{run}:slice",
        ),
        out_dir / "slice.out",
    )
    fo_modes["slice"] = recorded_fall_open_mode(l_sl)
    # (6) the registered secondary scorer, report-only
    w_sec, l_sec = _run_scorer(
        _argv(pack, families, on_roles, arm, f"{run}:on-strict50", "--overlap", "strict50"),
        out_dir / "secondary.out",
    )
    fo_modes["secondary"] = recorded_fall_open_mode(l_sec)
    # (7) report-only legs, lower bounds
    ro_lines = []
    for leg in REPORT_ONLY:
        if leg not in captures:
            ro_lines.append(f"REPORT-ONLY {leg}: not captured")
            continue
        w, l_ro = _run_scorer(
            _argv(
                pack,
                families,
                {**base, "X": captures[leg], "KW0": captures["KW0"]},
                arm,
                f"{run}:{leg}",
            ),
            out_dir / f"report-only-{leg}.out",
        )
        fo_modes[leg] = recorded_fall_open_mode(l_ro)
        ro_lines.append(
            f"REPORT-ONLY {leg}: word {w} (a LOWER bound: option B leaves {unlabelled_heads(items, captures[leg], arm)}"
            " head-12 chunks unlabelled; never a verdict input)"
            + (" — KW1 reads 'carry + absorb', never 'carry'" if leg == "KW1" else "")
        )
    # (8) relay
    t = RL.table()
    relay: list[str] = []
    for name in ("kw0-first.out", "on.out", "slice.out"):
        lines = (out_dir / name).read_text(encoding="utf-8").splitlines()
        relay += RL.scan(lines, t) + RL.scan_noreading(lines, t) + RL.scan_kw0(lines)
    (out_dir / "relay.out").write_text("\n".join(relay) + "\n", encoding="utf-8")
    if w_kw0 != "FAIL":
        word, why = (
            "NO READING",
            (
                f"KW0-first read {w_kw0}, not FAIL: the instrument could not see the lever's known-worse on the real pack"
            ),
        )
    elif w_on == "NO READING":
        word, why = (
            "NO READING",
            "the ON contrast read NO READING (noise gate, KW0 validity or AA' validity)",
        )
    elif w_sl != w_on:
        word, why = "NO READING", f"the re-run slice did not repeat (slice {w_sl} vs ON {w_on})"
    else:
        word, why = w_on, "KW0-first FAIL, ON decisive, slice repeated"
    final = [
        f"ROW4 KW0-FIRST word {w_kw0} (required FAIL) | ON word {w_on} | SLICE word {w_sl}"
        f" | populations whole {len(items)} + family_collapsed {n_fam}"
        f" | family coverage {coverage} of {len(items)} in families of >= 2",
        "FALL-OPEN recorded keyword fall-opens by leg (as each run recorded its mode: "
        f"{fall_open_mode_summary(fo_modes)}): "
        + ", ".join(f"{leg} {n}" for leg, n in sorted(fall_open.items())),
        f"SECONDARY strict50 word {w_sec} (report-only, never a verdict input; relayed beside the word if it differs:"
        f" {'differs' if w_sec != w_on else 'same'})",
        *ro_lines,
        f"ROW4-WORD {run}: {word} ({why}) -> C0: {C0[word]}",
    ]
    (out_dir / "final.txt").write_text("\n".join(final) + "\n", encoding="utf-8")
    return {
        "kw0_first": w_kw0,
        "on": w_on,
        "slice": w_sl,
        "secondary": w_sec,
        "word": word,
        "why": why,
        "families": n_fam,
        "family_coverage": coverage,
        "fall_open": fall_open,
        "fall_open_modes": fo_modes,
    }


def _caps(specs: Sequence[str]) -> dict[str, Path]:
    out = {}
    for spec in specs:
        leg, _, p = spec.partition("=")
        out[leg] = Path(p)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("noise-gate")
    g.add_argument("--pack", type=Path, required=True)
    g.add_argument(
        "--capture",
        action="append",
        required=True,
        help="LEG=<capture.jsonl> for AA, AA_CAP, AA_BLD",
    )
    g.add_argument("--arm", default="CS")
    s = sub.add_parser("slice")
    s.add_argument("--pack", type=Path, required=True)
    s.add_argument("--queries", type=Path, required=True)
    s.add_argument("--seed", type=int, required=True)
    s.add_argument("--n", type=int, default=SLICE_N)
    s.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("score")
    c.add_argument("--pack", type=Path, required=True, help="the LABELLED pack (cs3_labels fold)")
    c.add_argument("--capture", action="append", required=True, help="LEG=<capture.jsonl>")
    c.add_argument("--arm", default="CS")
    c.add_argument(
        "--families",
        type=Path,
        default=None,
        help="rows carrying member_qids (the translation families)",
    )
    c.add_argument("--prereg-b", type=Path, required=True)
    c.add_argument("--run", required=True)
    c.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "noise-gate":
            r = noise_gate(a.pack, _caps(a.capture), a.arm)
            print(
                f"NOISE-GATE n {r['n']} | f_rep {r['f_rep']} <= floor({Q_STOP} x n) = {r['threshold']}: {r['word']}"
                + " | fall-open KEPT by leg "
                + ", ".join(f"{k} {v}" for k, v in sorted(r["fall_open_kept"].items()))
            )
            return 0 if r["word"] == "GO-ON" else 20
        if a.cmd == "slice":
            if "local-only" not in a.out.parts:
                raise Row4Refused(
                    "--out carries question text: write it under a local-only/ directory"
                )
            items = {str(r["id"]): r for r in _jsonl(a.pack)}
            mem = set(slice_members(sorted(items), seed=a.seed, n=a.n))
            rows = [r for r in _jsonl(a.queries) if str(r["qid"]) in mem]
            if len(rows) != len(mem):
                raise Row4Refused("a slice member has no row in --queries")
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(
                "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
                encoding="utf-8",
            )
            by = {k: sum(1 for q in mem if items[q].get("class") == k) for k in ("P1", "P2", "P3")}
            print(f"SLICE seed {a.seed} n {len(mem)} | by class {by} | sha256 {_sha(a.out)}")
            return 0
        r = score_row4(pack=a.pack, captures=_caps(a.capture), arm=a.arm, families=a.families, prereg_b=a.prereg_b,
                       run=a.run, out_dir=a.out_dir)  # fmt: skip
        print((Path(a.out_dir) / "final.txt").read_text(encoding="utf-8"), end="")
        return WORD_EXIT[r["word"]]
    except Row4Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 30


if __name__ == "__main__":
    sys.exit(main())
