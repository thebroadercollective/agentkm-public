"""score_row3 — the eval/tools COPY (session 130, lane CSBUILD) of the card's reference scorer
eval/reports/session-130/card3/probes/score_row3.py (PLAN-r5 Row 3-4f: PREREG-A pins both shas). Every rule-bearing function
(b_at, band, klass, units, load_capture, head12, hit, sha_of, worse, rule) is BYTE-IDENTICAL to the probe's
(tests/unit/eval_tools/test_score_row3_tool.py), and with default flags `score` prints exactly the probe's lines. ADDITIONS,
all opt-in (a default-flag run cannot see them):
  --kw0-movable pack   the KW0 movable set = the PREREG pack's `kw0_movable` flag over its P1 questions (Row 4), instead of
                       the probe's frozen-data construct (the 40 % of P1 with the smallest sha256(qid));
                       it also prints `KW0-MOVABLE n .. | AA hits .. | AA hit rate ..` (Fable card3 r2 MINOR-A: the relay
                       prints it beside a KW0 NO READING);
  --overlap strict50   the REGISTERED SECONDARY scorer (PLAN-r5 2.8, Fable card3 r2 MINOR-B; report-only, never a verdict
                       input): a chunk counts for a gold unit iff it overlaps >= 0.50 of the unit's characters (same doc).
                       The pinned any-overlap function is restored after the run.
  --fall-open MODE     (lane CSFLAG, PREREG-A B16; CLAUDE.md D-IMPL-322 D-10) a question whose capture row carries a RECORDED
                       keyword fall-open flag (cs3_capture.FALL_OPEN_FLAGS; any other flag on a row REFUSES, exit 2):
                       `primary` (every Row 4 run, the KW0-first run included): the contrast KEEPS the fall-opens
                       (production falls open the same way) and names them, and the in-rule KW0 validity count keeps them
                       too (owner R-130-21 "Keep all 630"). `control` (D-IMPL-322 D-10; not used by Row 4): a question
                       recorded in EITHER arm (AA or X; KW0 too) leaves every population and the KW0 validity set. The
                       header line states the rule its mode applied (FALL_OPEN_RULE; OI-661). Every population line is
                       preceded by its `FALL-OPEN [pop]` count. `off` (default) = the probe's behaviour, byte for byte.
                       Never combined with --resample (refused).
The card probe's original header follows.

score_row3 (session 130, lane CARD3): the REFERENCE IMPLEMENTATION of codesplit Row 3's pinned verdict rule "F2M2"
(PLAN-r4 section 2), run on frozen rp_capture captures. It is the scorer the card's C1 / C3 / C4 RERUN / DETERMINISTIC
fields execute on REAL outputs; Row 4's committed scorer is this file (copied under eval/tools/ at the build, sha pinned
in PREREG-A). Zero model calls, no DB, no network; reads JSONL only; prints COUNTS only (no qids, no text, no ids).

Per question the 0/1 scalar h_X = 1 iff EVERY need-group of the question has >= 1 grade >= 2 gold unit overlapped (same
doc, spans overlap — rp_readings `_overlaps`) by a chunk of arm X's reranked head-12 (rp_readings `select`, tau 0.50,
keep_top 12). A pack without need-group keys has ONE group per question (any gold unit). d_X = h_X - h_AA.
Classes (R-114-5/6/8/9): the pack's `class` column when present (Row 4: the frozen 4b class key), else from `pair`
"<query lang>-<evidence lang>": en -> {en, ru, zh, es} = P1; en -> anything else = P2; non-en -> non-en = P2; non-en -> en
= P3.
Populations: whole; family_collapsed = one question per translation family (family = the pool's need unit `member_qids`;
the representative is the smallest qid), else every question is its own family.
Rule (alpha_x 0.005, alpha_v 0.002, q_stop 0.08 — PLAN-r4 section 2):
  per population: f_rep = max(#(AA_CAP != AA), #(AA_BLD != AA)); q_rep = f_rep / n_pop; f_x = max(f_rep, #(X != AA));
  per class k: Brep_k = max(|net_k(AA_CAP-AA)|, |net_k(AA_BLD-AA)|, b(n_k, q_rep, alpha_x));
               Bx_k = max(Brep_k, b(n_k, f_x / n_pop, alpha_x)); Bv_k = b(n_k, q_rep, alpha_v);
  WORSE(X) iff W1 | W2 | W3 against Bx in EITHER population (W1 P1 net <= -B1; W2 P1 net <= 0 and P2 net <= -B2;
  W3 P1, P2 net <= 0 and P3 net <= -B3).
  STOP iff f_rep(whole) > floor(q_stop * n_whole) (the in-run noise gate, read on the replicate legs only).
  VALID iff not STOP and KW0's P1 loss count over its MOVABLE P1 set >= Brep_P1(whole) + 1 and AA_BLD reads NOT-WORSE
  against Bv in both populations.
  Verdict: VALID & NOT-WORSE -> PASS (fence_split ON); VALID & WORSE -> FAIL (stays OFF); else NO READING.
KW0 on frozen data (`--kw0 construct`): X's capture with every chunk that overlaps a gold unit of a KW0-movable question
removed from its reranked list before selection (the KW0 mechanism: the split code is unreachable by every arm); the
movable set = the 40 % of P1 questions with the smallest sha256(qid) (deterministic). In Row 4 KW0 is a captured arm and
its movable set the PREREG's.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
sys.path[:0] = [str(_ROOT / "src"), str(_ROOT / "eval" / "tools")]

from rp_readings import _overlaps, select  # noqa: E402  # pyright: ignore[reportPrivateUsage]

#: the pinned any-overlap test (rp_readings `_overlaps`); `hit` reads the module global `_overlaps`, which a strict50 run
#: rebinds for its duration only
_PINNED_OVERLAPS = _overlaps
OVERLAP_MODES = ("any", "strict50")
STRICT_MIN_FRACTION = 0.50

TAU = 0.50
ALPHA_X = 0.005
ALPHA_V = 0.002
Q_STOP = 0.08
KW0_SHARE = 0.40
FIRST_CLASS_EVIDENCE = ("en", "ru", "zh", "es")


@cache
def b_at(n: int, q_milli: int, alpha_micro: int) -> int:
    """Smallest b >= 1 with P(net <= -b) <= alpha when each of n questions is +1 / -1 w.p. q / 2 (exact)."""
    q = q_milli / 1000
    alpha = alpha_micro / 1e6
    pm = [0.0] * (2 * n + 1)
    pm[n] = 1.0
    for _ in range(n):
        nx = [p * (1 - q) for p in pm]
        for i in range(1, 2 * n + 1):
            nx[i] += pm[i - 1] * q / 2
        for i in range(2 * n):
            nx[i] += pm[i + 1] * q / 2
        pm = nx
    cdf, acc = [], 0.0
    for p in pm:
        acc += p
        cdf.append(acc)
    b = 0
    while (
        b <= n and cdf[n - b] > alpha
    ):  # b = n + 1: no net reaches alpha (the class cannot read WORSE)
        b += 1
    return max(b, 1)


def band(n: int, f: int, n_pop: int, alpha: float) -> int:
    return b_at(n, int(math.ceil(f / n_pop * 1000 - 1e-9)), int(round(alpha * 1e6)))


def klass(item: Mapping[str, Any]) -> int:
    c = item.get("class")
    if c in ("P1", "P2", "P3"):
        return int(str(c)[1]) - 1
    ql, _, ev = str(item.get("pair") or "").partition("-")
    if ql == "en":
        return 0 if ev in FIRST_CLASS_EVIDENCE else 1
    return 2 if ev == "en" else 1


def units(item: Mapping[str, Any]) -> list[list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for j in item.get("judgments", []):
        if int(j.get("grade", 0)) >= 2:
            groups.setdefault(str(j.get("need_group", "_")), []).append(dict(j))
    return [groups[k] for k in sorted(groups)]


def load_capture(path: str, arm: str) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    out: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("arms"), dict):
                continue
            rec = row["arms"].get(arm)
            if isinstance(rec, dict) and rec.get("reranked") is not None:
                out[str(row["qid"])] = (rec, row["chunks"])
    return out


def head12(
    qid: str, arm: str, rec: Mapping[str, Any], chunks: Mapping[str, Any], drop: frozenset[str]
) -> list[str]:
    if drop:
        rec = dict(rec)
        rec["reranked"] = [[c, s] for c, s in rec["reranked"] if str(c) not in drop]
    return select(rec, chunks, qid=qid, arm=arm, tau=TAU)["head12"]


def hit(item: Mapping[str, Any], head: Sequence[str], chunks: Mapping[str, Any]) -> int:
    gs = units(item)
    return int(bool(gs) and all(any(_overlaps(chunks[c], u) for c in head for u in g) for g in gs))


def sha_of(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]


def worse(nets: Sequence[int], b: Sequence[int]) -> bool:
    return (
        nets[0] <= -b[0]
        or (nets[0] <= 0 and nets[1] <= -b[1])
        or (nets[0] <= 0 and nets[1] <= 0 and nets[2] <= -b[2])
    )


def rule(
    h: Mapping[str, Mapping[str, int]],
    cls: Mapping[str, int],
    pops: Mapping[str, Sequence[str]],
    kw0_mov: frozenset[str],
    label: str,
) -> tuple[str, list[str]]:
    """The pinned verdict rule F2M2 on 0/1 hit vectors (roles AA, AA_CAP, AA_BLD, X, KW0): the ONE implementation
    the scorer and the parity probe (c4_parity.py) both call."""
    lines: list[str] = []
    w_x = w_v = False
    stop = False
    kw0_ok = True
    for pname, pq in pops.items():
        n_pop = len(pq)
        dcap = {q: h["AA_CAP"][q] - h["AA"][q] for q in pq}
        dbld = {q: h["AA_BLD"][q] - h["AA"][q] for q in pq}
        dx = {q: h["X"][q] - h["AA"][q] for q in pq}
        f_rep = max(sum(v != 0 for v in dcap.values()), sum(v != 0 for v in dbld.values()))
        f_x = max(f_rep, sum(v != 0 for v in dx.values()))
        brep, bx, bv, nx, nv = [], [], [], [], []
        for k in range(3):
            m = [q for q in pq if cls[q] == k]
            nk = len(m)
            if nk == 0:
                brep.append(10**9)
                bx.append(10**9)
                bv.append(10**9)
                nx.append(0)
                nv.append(0)
                continue
            br = max(
                abs(sum(dcap[q] for q in m)),
                abs(sum(dbld[q] for q in m)),
                band(nk, f_rep, n_pop, ALPHA_X),
            )
            brep.append(br)
            bx.append(max(br, band(nk, f_x, n_pop, ALPHA_X)))
            bv.append(band(nk, f_rep, n_pop, ALPHA_V))
            nx.append(sum(dx[q] for q in m))
            nv.append(sum(dbld[q] for q in m))
        wx, wv = worse(nx, bx), worse(nv, bv)
        w_x |= wx
        w_v |= wv
        lines.append(
            f"[{pname}] n {n_pop} | f_rep {f_rep} f_x {f_x} | lever nets P1/P2/P3 {nx[0]:+d}/{nx[1]:+d}/{nx[2]:+d}"
            f" vs bands {'/'.join(str(b) if b < 10**9 else '-' for b in bx)} -> {'WORSE' if wx else 'NOT-WORSE'}"
            f" | AA_BLD nets {nv[0]:+d}/{nv[1]:+d}/{nv[2]:+d} vs {'/'.join(str(b) if b < 10**9 else '-' for b in bv)}"
            f" -> {'WORSE' if wv else 'NOT-WORSE'}"
        )
        if pname == "whole":
            stop = f_rep > math.floor(Q_STOP * n_pop)
            losses = sum(1 for q in kw0_mov if h["KW0"][q] - h["AA"][q] == -1)
            kw0_ok = losses >= brep[0] + 1
            lines.append(
                f"[whole] noise gate f_rep {f_rep} <= floor({Q_STOP} x {n_pop}) = {math.floor(Q_STOP * n_pop)}:"
                f" {'GO-ON' if not stop else 'STOP'} | KW0 P1 losses {losses} >= Brep_P1 + 1 = {brep[0] + 1}:"
                f" {'yes' if kw0_ok else 'no'}"
            )
    valid = (not stop) and kw0_ok and not w_v
    if valid and not w_x:
        word = "PASS"
        lines.append(
            f"VERDICT {label}: NOT-WORSE, instrument VALID -> PASS (recommend fence_split ON)"
        )
    elif valid:
        word = "FAIL"
        lines.append(f"VERDICT {label}: WORSE, instrument VALID -> FAIL (keep fence_split OFF)")
    else:
        word = "NO READING"
        why = (
            "noise gate STOP"
            if stop
            else ("KW0 did not read its loss" if not kw0_ok else "AA_BLD read WORSE")
        )
        lines.append(f"VERDICT {label}: NO READING ({why}) -> owner")
    return word, lines


def _score(args: argparse.Namespace) -> tuple[str, list[str]]:
    lines: list[str] = []
    pack = {}
    for p in args.pack.split(","):
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                pack[str(r["id"])] = r
    family: dict[str, str] = {}
    for p in (args.pool or "").split(","):
        if not p:
            continue
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                mem = sorted(str(q) for q in (r.get("member_qids") or []))
                for q in mem:
                    family.setdefault(q, mem[0])
    roles = {}
    for spec in args.role:
        role, _, rest = spec.partition("=")
        path, _, arm = rest.rpartition(":")
        roles[role] = (path, arm, load_capture(path, arm))
    for need in ("AA", "AA_CAP", "AA_BLD", "X"):
        if need not in roles:
            raise SystemExit(f"missing role {need}")
    qids = sorted(
        q
        for q in pack
        if units(pack[q]) and all(q in roles[r][2] for r in ("AA", "AA_CAP", "AA_BLD", "X"))
    )
    fo_mode = getattr(args, "fall_open", "off")
    fo: dict[str, frozenset[str]] = {}
    fo_excluded: frozenset[str] = frozenset()
    if fo_mode != "off":
        if args.resample > 0:
            raise SystemExit(
                "--fall-open is a Row 4 reading of real captures: never with --resample"
            )
        fo = {role: fall_open_qids(v[0]) for role, v in roles.items()}
        if fo_mode == "control":
            # D-10: the known-worse contrast excludes a question on the RECORDED flag of EITHER arm (never a proxy)
            fo_excluded = frozenset(
                q for q in qids if q in fo["AA"] or q in fo["X"] or q in fo.get("KW0", frozenset())
            )
            qids = [q for q in qids if q not in fo_excluded]
    cls = {q: klass(pack[q]) for q in qids}
    p1 = sorted(
        (q for q in qids if cls[q] == 0), key=lambda q: hashlib.sha256(q.encode()).hexdigest()
    )
    kw0_mov = frozenset(p1[: int(round(KW0_SHARE * len(p1)))])
    if getattr(args, "kw0_movable", "sha40") == "pack":
        # Row 4: the PREREG pack's authored + item-audited (I5) flag, never the frozen-data construct
        kw0_mov = frozenset(q for q in p1 if bool(pack[q].get("kw0_movable")))
    kw0_mov_dropped = 0
    if fo_mode == "control" and getattr(args, "kw0_movable", "sha40") == "pack":
        kw0_mov_dropped = sum(
            1 for q in fo_excluded if klass(pack[q]) == 0 and bool(pack[q].get("kw0_movable"))
        )
    # owner R-130-21 ("Keep all 630"): ``primary`` KEEPS a fall-open question in the in-rule KW0 validity count too — PLAN-r6
    # 2.2b registered that count over the whole pack, and the keyword slot is identical in both arms of every Row 4 contrast
    h: dict[str, dict[str, int]] = {}
    for role in ("AA", "AA_CAP", "AA_BLD", "X"):
        _path, arm, cap = roles[role]
        h[role] = {
            q: hit(pack[q], head12(q, arm, cap[q][0], cap[q][1], frozenset()), cap[q][1])
            for q in qids
        }
    if args.x_loss > 0:
        # instrument test only: X = AA's own capture with the gold of ceil(x_loss x |P1|) P1 questions that AA hits made
        # unreachable (the R-129-10 sizing loss, built on real captures by the KW0 mechanism); never in Row 4
        _path, arm, cap = roles["AA"]
        hits1 = sorted(
            (q for q in qids if cls[q] == 0 and h["AA"][q] == 1),
            key=lambda q: hashlib.sha256(f"xloss|{q}".encode()).hexdigest(),
        )
        lost = set(hits1[: math.ceil(args.x_loss * sum(cls[q] == 0 for q in qids))])
        for q in qids:
            rec, chunks = cap[q]
            drop_x: frozenset[str] = frozenset()
            if q in lost:
                gold = [u for g in units(pack[q]) for u in g]
                drop_x = frozenset(
                    str(c)
                    for c, _s in rec["reranked"]
                    if any(_overlaps(chunks[str(c)], u) for u in gold)
                )
            h["X"][q] = hit(pack[q], head12(q, arm, rec, chunks, drop_x), chunks)
    if args.kw0 == "construct":
        _path, arm, cap = roles["X"]
        h["KW0"] = {}
        for q in qids:
            rec, chunks = cap[q]
            drop: frozenset[str] = frozenset()
            if q in kw0_mov:
                gold = [u for g in units(pack[q]) for u in g]
                drop = frozenset(
                    str(c)
                    for c, _s in rec["reranked"]
                    if any(_overlaps(chunks[str(c)], u) for u in gold)
                )
            h["KW0"][q] = hit(pack[q], head12(q, arm, rec, chunks, drop), chunks)
    else:
        _path, arm, cap = roles["KW0"]
        h["KW0"] = {
            q: hit(pack[q], head12(q, arm, cap[q][0], cap[q][1], frozenset()), cap[q][1])
            for q in qids
        }
    if args.resample > 0:
        # instrument test only: the REAL per-question outcome vectors (every role's 0/1 hit, class, family, KW0 flag)
        # resampled WITH REPLACEMENT to the pack size, class shares kept (largest remainder), seeded; a draw keeps its
        # source family, so the collapsed population collapses duplicates back (it reads the source-size vectors)
        rng = random.Random(args.seed)
        n_src = len(qids)
        quota = {k: args.resample * sum(cls[q] == k for q in qids) // n_src for k in range(3)}
        for k in sorted(
            range(3), key=lambda k: -(args.resample * sum(cls[q] == k for q in qids) % n_src)
        ):
            if sum(quota.values()) < args.resample and any(cls[q] == k for q in qids):
                quota[k] += 1
        new: list[str] = []
        for k in range(3):
            pool_k = [q for q in qids if cls[q] == k]
            for i in range(quota[k]):
                src = rng.choice(pool_k)
                nid = f"{src}#{k}.{i}"
                new.append(nid)
                cls[nid] = k
                family[nid] = family.get(src, src)
                for role in h:
                    h[role][nid] = h[role][src]
                if src in kw0_mov:
                    kw0_mov = kw0_mov | {nid}
        kw0_mov = frozenset(q for q in kw0_mov if q in set(new))
        qids = sorted(new)
    rep_of: dict[str, str] = {}
    for q in qids:
        rep_of.setdefault(family.get(q, q), q)
    collapsed = sorted(rep_of.values())
    pops = {"whole": qids, "collapsed": collapsed}
    lines.append(
        f"inputs: pack {','.join(sha_of(p) for p in args.pack.split(','))} | "
        + " | ".join(f"{r} {sha_of(v[0])}:{v[1]}" for r, v in sorted(roles.items()))
        + f" | kw0 {args.kw0} | x_loss {args.x_loss} | resample {args.resample} seed {args.seed}"
    )
    lines.append(
        f"questions {len(qids)} (P1 {sum(cls[q] == 0 for q in qids)} P2 {sum(cls[q] == 1 for q in qids)}"
        f" P3 {sum(cls[q] == 2 for q in qids)}) | families {len(collapsed)} | KW0 movable P1 {len(kw0_mov)}"
        f" | AA hit rate {sum(h['AA'][q] for q in qids) / max(1, len(qids)):.3f}"
    )
    if getattr(args, "kw0_movable", "sha40") == "pack":
        # Fable card3 r2 MINOR-A: the movable set's AA hit rate decides whether the KW0-first route can open (the relay
        # prints it beside a KW0 NO READING, with the executed floor at the run's own f_x)
        mov_hits = sum(h["AA"][q] for q in kw0_mov)
        lines.append(
            f"KW0-MOVABLE n {len(kw0_mov)} | AA hits {mov_hits} | AA hit rate"
            f" {mov_hits / max(1, len(kw0_mov)):.3f} | P1 n {sum(cls[q] == 0 for q in qids)}"
            f" | P1 non-movable AA misses {sum(1 for q in qids if cls[q] == 0 and q not in kw0_mov and h['AA'][q] == 0)}"
        )
    if getattr(args, "overlap", "any") == "strict50":
        lines.append(
            f"overlap strict50: SECONDARY scorer (PLAN-r5 2.8; report-only, never a verdict input) — a chunk counts"
            f" for a gold unit iff it overlaps >= {STRICT_MIN_FRACTION:.2f} of the unit"
        )
    if fo_mode != "off":
        by_role = ", ".join(f"{r} {len(fo[r])}" for r in sorted(fo))
        lines.append(
            f"FALL-OPEN mode {fo_mode} ({FALL_OPEN_RULE[fo_mode]}; recorded keyword fall-open flags, PREREG-A B16)"
            " | recorded by"
            f" role: {by_role} | excluded from every population {len(fo_excluded)}"
            f" | dropped from the KW0 validity set {kw0_mov_dropped}"
        )
        for pname, pq in pops.items():
            kept = sum(1 for q in pq if q in fo["AA"] or q in fo["X"])
            lines.append(
                f"FALL-OPEN [{pname}] n {len(pq)} | fall-open questions KEPT (AA or X recorded) {kept}"
                f" | excluded {len(fo_excluded) if pname == 'whole' else 'see whole'}"
            )
    word, rl = rule(h, cls, pops, kw0_mov, args.label)
    return word, lines + rl


FALL_OPEN_MODES = ("off", "primary", "control")
#: the rule each mode APPLIES, as its header line states it (OI-661 / F-s130-14: the s130 header cited D-IMPL-322 D-10 in
#: primary mode too, whose KW0 validity set keeps the fall-opens by owner R-130-21 — D-10's exclusion is ``control`` only)
FALL_OPEN_RULE = {
    "primary": "kept + named in every population and the KW0 validity set: owner R-130-21",
    "control": "excluded on either arm's recorded flag: D-IMPL-322 D-10",
}


def fall_open_qids(path: str) -> frozenset[str]:
    """The qids whose capture row carries a RECORDED keyword fall-open flag (cs3_capture.FALL_OPEN_FLAGS, the closed
    allow-list the leg driver settles on). A row carrying ANY other flag REFUSES (SystemExit): an unknown flag is never read
    as a fall-open, and never silently ignored (lane CSFLAG, B16)."""
    from cs3_capture import FALL_OPEN_FLAGS

    out: set[str] = set()
    other = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            flags = row.get("flags") or []
            if not flags:
                continue
            if all(isinstance(f, str) and f in FALL_OPEN_FLAGS for f in flags):
                out.add(str(row["qid"]))
            else:
                other += 1
    if other:
        raise SystemExit(
            f"--fall-open: {other} capture row(s) of {sha_of(path)} carry a flag outside the fall-open allow-list"
        )
    return frozenset(out)


def overlap_fraction(c: Mapping[str, Any], u: Mapping[str, Any]) -> float:
    """The share of gold unit ``u``'s characters that chunk ``c`` overlaps (0 unless the pinned `_overlaps` holds) — the
    reviewer's L5 `frac` (eval/reports/session-130/card3/review-r1-probes/l5/overlap_probe.py), verbatim in effect."""
    if not _PINNED_OVERLAPS(c, u):
        return 0.0
    lo = max(int(c["char_start"]), int(u["char_start"]))
    hi = min(int(c["char_end"]), int(u["char_end"]))
    return max(0, hi - lo) / max(1, int(u["char_end"]) - int(u["char_start"]))


def strict_overlaps(c: Mapping[str, Any], u: Mapping[str, Any]) -> bool:
    return overlap_fraction(c, u) >= STRICT_MIN_FRACTION


def score(args: argparse.Namespace) -> tuple[str, list[str]]:
    """The probe's `score` (here `_score`) under the chosen overlap mode; the pinned function is always restored."""
    global _overlaps
    mode = getattr(args, "overlap", "any")
    if mode not in OVERLAP_MODES:
        raise SystemExit(f"--overlap {mode!r} not in {OVERLAP_MODES}")
    if mode == "strict50":
        _overlaps = strict_overlaps
    try:
        return _score(args)
    finally:
        _overlaps = _PINNED_OVERLAPS


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--pack", required=True, help="gold queries.jsonl (comma-separated for several)"
    )
    ap.add_argument(
        "--pool", default="", help="labelling pool(s) carrying member_qids (the family map)"
    )
    ap.add_argument(
        "--role",
        action="append",
        required=True,
        help="ROLE=<capture.jsonl>:<arm>, ROLE in AA AA_CAP AA_BLD X KW0",
    )
    ap.add_argument("--kw0", choices=("construct", "role"), default="construct")
    ap.add_argument(
        "--x-loss",
        type=float,
        default=0.0,
        help="instrument test: X = AA with this P1 share's gold removed",
    )
    ap.add_argument(
        "--resample",
        type=int,
        default=0,
        help="instrument test: resample the real outcome vectors to N",
    )
    ap.add_argument("--seed", type=int, default=1303)
    ap.add_argument("--label", required=True)
    # eval/tools additions (default = the probe's behaviour, byte for byte)
    ap.add_argument(
        "--kw0-movable",
        choices=("sha40", "pack"),
        default="sha40",
        help="the KW0 movable set: sha40 = the probe's construct; pack = the PREREG pack's kw0_movable flags (Row 4)",
    )
    ap.add_argument(
        "--overlap",
        choices=OVERLAP_MODES,
        default="any",
        help="any = the pinned scorer; strict50 = the registered secondary scorer (report-only, PLAN-r5 2.8)",
    )
    ap.add_argument(
        "--fall-open",
        choices=FALL_OPEN_MODES,
        default="off",
        help="D-IMPL-322 D-10: primary = keep + name (X = the lever); control = exclude on either arm's recorded flag"
        " (X = the known-worse KW0); off = the probe's behaviour",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    word, lines = score(parser().parse_args(argv))
    print("\n".join(lines))
    return {"PASS": 0, "FAIL": 10, "NO READING": 20}[word]


if __name__ == "__main__":
    sys.exit(main())
