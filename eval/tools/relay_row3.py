"""relay_row3 — the eval/tools COPY (session 130, lane CSBUILD) of the card's relay rule
eval/reports/session-130/card3/probes/relay_row3.py (PLAN-r5 2.3b / Row 3-4f: PREREG-A pins both shas and the pinned table's).
`relay` and `scan` are BYTE-IDENTICAL to the probe's (tests/unit/eval_tools/test_relay_row3_tool.py); the pinned table is read
from its committed card path (``PINNED``; ``--pinned`` overrides, its sha256 is printed). ADDITION (Fable card3 r2 MINOR-A):
`scan_kw0` prints, beside a KW0 NO READING (a ``:kw0-first`` VERDICT whose word is not FAIL, or a NO READING whose reason is
``KW0 did not read its loss``), the movable set's AA hit rate (score_row3 --kw0-movable pack's ``KW0-MOVABLE`` line) and the
EXECUTED floor at the run's own f_x: the smallest movable AA hit rate r with floor(r x n_mov) - G >= B1, G = every P1
non-movable AA miss credited to the lever as a gain (the most hostile case, the reviewer's E12), B1 = max(the run's printed P1
band, band(n_P1, f_x, n, 0.005)). Below the floor the route to a KW0 NO READING is open by arithmetic, so the owner sees WHY.
The card probe's original header follows.

RELAY RULE (session 130, lane CARD3B; folds Fable card3 r1 MINOR-1): the pre-registered relay printed beside Row 4's word.

For every VERDICT of a score_row3 output: the observed f_rep(whole) and n -> the implied capture noise q = f_rep / n -> the
PINNED C4 table's P(same) at that q (c4_sim_pinned.out; the smallest grid q >= the implied q, minimum over P_HIT, per family:
known-better = null / gain / churn, known-worse = sizing). An implied q > 0.05 is relayed as "a word BELOW the C4 floor at the
observed noise" (the owner decides its standing, R-127-8); an implied q beyond the grid (> 0.08) has no pinned P(same). The relay
never changes the word. The C4 band's upper edge (q 0.03) is enforced by NO instrument; the noise gate (f_rep > floor(0.08 n))
is a gross-noise STOP, not the band. Zero model calls, no DB. Counts only.
Usage: relay_row3.py <score_row3 output> [...]  |  relay_row3.py --demo
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parents[2] / "eval" / "reports" / "session-130" / "card3" / "probes"
#: the card's pinned C4 table (c4_sim_pinned.out), read by its committed path; PREREG-A pins its sha256
PINNED = HERE / "c4_sim_pinned.out"
BETTER, WORSE = ("null", "gain", "churn"), ("sizing",)
FLOOR_Q = 0.05
_ROW = re.compile(r"^(?P<q>0\.\d+) \| (?P<h>[\d.]+) \| (?P<case>\w+) \| (?P<p>[\d.]+) \|")
_WHOLE = re.compile(r"^\[whole\] n (?P<n>\d+) \| f_rep (?P<f>\d+) ")
_VERDICT = re.compile(r"^VERDICT (?P<label>\S+): .*-> (?P<word>PASS|FAIL|NO READING)")


def table() -> dict[float, dict[str, float]]:
    t: dict[float, dict[str, float]] = defaultdict(dict)
    for ln in PINNED.read_text(encoding="utf-8").splitlines():
        m = _ROW.match(ln)
        if m:
            q, case, p = float(m["q"]), m["case"], float(m["p"])
            fam = "better" if case in BETTER else ("worse" if case in WORSE else "")
            if fam:
                t[q][fam] = min(t[q].get(fam, 1.0), p)
    return dict(t)


def relay(n: int, f_rep: int, word: str, label: str, t: dict[float, dict[str, float]]) -> str:
    q = f_rep / n
    grid = [g for g in sorted(t) if g >= q - 1e-12]
    if not grid:
        return f"RELAY {label}: word {word} | f_rep {f_rep} of n {n} -> implied q {q:.3f} BEYOND the pinned grid (> {max(t):.3f}): no pinned P(same) | BELOW-FLOOR word"
    g = grid[0]
    below = q > FLOOR_Q
    return (
        f"RELAY {label}: word {word} | f_rep {f_rep} of n {n} -> implied q {q:.3f} -> pinned row q {g:.3f}:"
        f" P(same) known-better {t[g]['better']:.3f} / known-worse {t[g]['worse']:.3f}"
        f" | {'BELOW-FLOOR word: a word below the C4 floor at the observed noise (owner decides its standing)' if below else 'inside the floor'}"
    )


def scan(lines: list[str], t: dict[float, dict[str, float]]) -> list[str]:
    out: list[str] = []
    n = f = None
    for ln in lines:
        m = _WHOLE.match(ln)
        if m:
            n, f = int(m["n"]), int(m["f"])
            continue
        v = _VERDICT.match(ln)
        if v and n is not None and f is not None:
            out.append(relay(n, f, v["word"], v["label"], t))
            n = f = None
    return out


_MOVABLE = re.compile(
    r"^KW0-MOVABLE n (?P<n>\d+) \| AA hits (?P<h>\d+) \| AA hit rate (?P<r>[\d.]+) \| P1 n (?P<p1>\d+)"
    r" \| P1 non-movable AA misses (?P<g>\d+)"
)
_WHOLE_FX = re.compile(
    r"^\[whole\] n (?P<n>\d+) \| f_rep (?P<f>\d+) f_x (?P<fx>\d+) \| lever nets P1/P2/P3 \S+ vs bands (?P<b1>\d+|-)/"
)
_KW0_LOSS = re.compile(r"KW0 P1 losses (?P<l>\d+) >= Brep_P1 \+ 1 = (?P<need>\d+): (?P<ok>yes|no)")
ALPHA_X = 0.005
#: any score_row3 VERDICT line, whatever its tail (the scorer prints "... NO READING (<why>) -> owner")
_VERDICT_ANY = re.compile(r"^VERDICT (?P<label>\S+): (?P<rest>.*)$")


def verdict_of(ln: str) -> tuple[str, str] | None:
    """(label, word) of a score_row3 VERDICT line — PASS / FAIL by the pinned `_VERDICT`, NO READING by its own text."""
    v = _VERDICT.match(ln)
    if v:
        return v["label"], v["word"]
    a = _VERDICT_ANY.match(ln)
    if a and a["rest"].startswith("NO READING"):
        return a["label"], "NO READING"
    return None


def scan_noreading(lines: list[str], t: dict[float, dict[str, float]]) -> list[str]:
    """F-CSBUILD-1: the pinned `scan` relays a VERDICT only when it ends "-> PASS|FAIL|NO READING", but score_row3 prints a
    NO READING as "VERDICT <label>: NO READING (<why>) -> owner" — so beside a REAL NO READING the pinned relay prints
    nothing (relay_demo.out's NO READING line was constructed in a shape the scorer never prints). This relays exactly the
    VERDICT lines `scan` skips, with the pinned `relay` itself; a line `scan` relays is never relayed twice."""
    out: list[str] = []
    n = f = None
    for ln in lines:
        m = _WHOLE.match(ln)
        if m:
            n, f = int(m["n"]), int(m["f"])
            continue
        if _VERDICT.match(ln):
            n = f = None
            continue
        v = verdict_of(ln)
        if v and n is not None and f is not None:
            out.append(relay(n, f, v[1], v[0], t))
            n = f = None
    return out


def kw0_route_floor(
    *, n_whole: int, n_p1: int, n_mov: int, gains: int, f_x: int, b1: int | None = None
) -> float | None:
    """MINOR-A's executed bound: the smallest movable AA hit rate r (step 0.01) at which KW0-as-X reads WORSE under W1 even
    when EVERY one of ``gains`` P1 non-movable AA misses turns into a lever gain: floor(r x n_mov) - gains >= B1, B1 =
    ``b1`` or band(n_p1, f_x, n_whole, 0.005) (score_row3.band, the scorer's own). None = no hit rate closes the route."""
    from score_row3 import band

    need = (
        band(n_p1, f_x, n_whole, ALPHA_X)
        if b1 is None
        else max(int(b1), band(n_p1, f_x, n_whole, ALPHA_X))
    )
    for r in range(0, 101):
        if int(r / 100 * n_mov) - gains >= need:
            return round(r / 100, 2)
    return None


def scan_kw0(lines: list[str]) -> list[str]:
    """RELAY-KW0 lines (MINOR-A) beside every KW0 NO READING of a score_row3 --kw0-movable pack output."""
    out: list[str] = []
    mov = whole = loss = None
    for ln in lines:
        m = _MOVABLE.match(ln)
        if m:
            mov, whole, loss = m, None, None
            continue
        w = _WHOLE_FX.match(ln)
        if w and whole is None:
            whole = w
        k = _KW0_LOSS.search(ln)
        if k:
            loss = k
        got = verdict_of(ln)
        if not got:
            continue
        v = {"label": got[0], "word": got[1]}
        kw0_first = v["label"].endswith(":kw0-first")
        kw0_reason = "KW0 did not read its loss" in ln
        if (
            mov is not None
            and whole is not None
            and ((kw0_first and v["word"] != "FAIL") or kw0_reason)
        ):
            n_mov, rate = int(mov["n"]), float(mov["r"])
            b1 = None if whole["b1"] == "-" else int(whole["b1"])
            floor_r = kw0_route_floor(
                n_whole=int(whole["n"]),
                n_p1=int(mov["p1"]),
                n_mov=n_mov,
                gains=int(mov["g"]),
                f_x=int(whole["fx"]),
                b1=b1,
            )
            side = (
                "no hit rate closes the route at this f_x"
                if floor_r is None
                else (
                    "BELOW the floor: the KW0-first route is open by arithmetic"
                    if rate < floor_r
                    else "AT OR ABOVE the floor"
                )
            )
            lv = (
                f" | KW0 P1 losses {loss['l']} vs needed {loss['need']} ({loss['ok']})"
                if loss
                else ""
            )
            out.append(
                f"RELAY-KW0 {v['label']}: word {v['word']} | movable n {n_mov} AA hit rate {rate:.3f}"
                f" | executed floor {floor_r if floor_r is not None else 'none'} at f_x {whole['fx']} (gains <= {mov['g']},"
                f" P1 n {mov['p1']}) | {side}{lv}"
            )
        mov = whole = loss = None
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("outputs", nargs="*")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument(
        "--pinned", default=None, help="override the pinned table path (its sha256 is printed)"
    )
    args = ap.parse_args()
    global PINNED
    if args.pinned:
        PINNED = Path(args.pinned)
    import hashlib

    t = table()
    print(
        f"pinned table {PINNED.name}: grid q {sorted(t)} | floor q {FLOOR_Q}"
        f" | sha256 {hashlib.sha256(PINNED.read_bytes()).hexdigest()}"
    )
    if args.demo:
        for p in (HERE / "c3_native_xloss.out", HERE / "c3_runs.out"):
            print(f"# REAL scorer output {p.name}")
            print("\n".join(scan(p.read_text(encoding="utf-8").splitlines(), t)))
        print("# CONSTRUCTED scorer lines at n 630 (relay-path demonstration only; no scorer ran)")
        for f_rep, word in ((13, "PASS"), (35, "PASS"), (45, "FAIL"), (60, "NO READING")):
            lines = [
                f"[whole] n 630 | f_rep {f_rep} f_x {f_rep} | x",
                f"VERDICT constructed-frep-{f_rep}: x -> {word}",
            ]
            print("\n".join(scan(lines, t)))
        return 0
    for p in args.outputs:
        lines = Path(p).read_text(encoding="utf-8").splitlines()
        print("\n".join(scan(lines, t) + scan_noreading(lines, t) + scan_kw0(lines)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
