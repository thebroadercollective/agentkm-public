"""EVAL.07 AT ZERO MODEL COST (KIT-PLAN r1 section 2): Z1, Z2 and the stub half of Z3 on SYNTHETIC fixtures (fixtures.py;
no corpus text, no model, no database). Z0 (B-0, census.py) needs the clone after the link tail; Z3's driver half (OFF 0
rows / 0 calls / 0 jobs, T-B's two known-bads and its keyed stub, AS-BUILT against P1 on G-SCOPED) needs P1's drivers:
both are printed as OWED, never as passed.

Each check prints one key line ending in PASS or FAIL (never both); the run's exit code is non-zero on any FAIL."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import audit as A
from . import const as K
from . import keymerge as KM
from . import manifest as M
from . import score as S
from . import stage as ST
from .fixtures import plants, script_detector, units_for, written

RULES = S.rules("a", "a", "a")


def _line(name: str, ok: bool, detail: str) -> tuple[str, bool]:
    return f"{name}: {detail} -> {'PASS' if ok else 'FAIL'}", ok


def _score(units, key) -> str:
    return S.report(units, key, RULES, arm="fixture")[0]


def z1() -> list[tuple[str, bool]]:
    """C1: renamed files, shuffled order, re-salted opaque ids, shard order and whitespace (C1 codepoints included) score
    or audit byte-equal; the trace reconciles."""
    out = []
    slots = M.wave1("z1-salt")
    box = [s for s in slots if s.part == "box" and s.box == "number:en-en"]
    units, key = units_for(box, {box[0].slot: (5, "NONE", None), box[1].slot: (9, "NONE", None)})
    p, pk = plants("en", 36, set_aside=(1, 33))
    base = _score(units + p, {**key, **pk})
    out.append(
        _line(
            "Z1 shuffled unit order",
            _score(list(reversed(units + p)), {**key, **pk}) == base,
            "byte-equal score",
        )
    )
    resalted = M.wave1("another-salt")
    rbox = [s for s in resalted if s.part == "box" and s.box == "number:en-en"]
    ru, rk = units_for(rbox, {rbox[0].slot: (5, "NONE", None), rbox[1].slot: (9, "NONE", None)})
    same_orders = [s.order for s in box] == [s.order for s in rbox] and [s.slot for s in box] != [
        s.slot for s in rbox
    ]
    out.append(
        _line(
            "Z1 re-salted opaque ids",
            same_orders and _score(ru + p, {**rk, **pk}) == base,
            "ids differ, orders and score byte-equal",
        )
    )
    with tempfile.TemporaryDirectory() as d:
        a, b = Path(d) / "a.jsonl", Path(d) / "zz-renamed.jsonl"
        for f, us in ((a, units[:40]), (b, units[40:] + p)):
            f.write_text("".join(json.dumps(u) + "\n" for u in us))
        loaded = S.load_units([b, a])
    out.append(
        _line(
            "Z1 renamed and split unit files",
            _score(loaded, {**key, **pk}) == base,
            "byte-equal score",
        )
    )
    cslots = M.canary("z1-canary")
    recs = [written(s) for s in cslots]
    ws = []
    for r in recs:
        r2 = json.loads(json.dumps(r))
        for d in r2.get("docs", []):
            d["text"] = d["text"].replace(" Other", "\u0085Other").replace(" Далее", "\u00a0Далее")
        ws.append(r2)
    by = M.by_id(cslots)
    one, two = A.audit_wave(recs, by, script_detector), A.audit_wave(ws, by, script_detector)
    out.append(
        _line(
            "Z1 whitespace with C1 codepoints",
            (one["passed"], one["failed"]) == (two["passed"], two["failed"]),
            f"audit {one['passed']} / {two['passed']} passed",
        )
    )
    imap1: dict[str, str] = {}
    s1, imap1 = ST.keyer_shards(
        cslots, {r["slot"]: r for r in recs}, read_salt="r1", prefix="k", size=8
    )
    s2, _ = ST.keyer_shards(
        list(reversed(cslots)), {r["slot"]: r for r in recs}, read_salt="r1", prefix="k", size=8
    )
    out.append(
        _line(
            "Z1 shard order",
            [x[0] for x in s1] == [x[0] for x in s2] and s1 == s2,
            "keyer shards equal whatever the slot order given",
        )
    )
    full = S.read_all(units + p, {**key, **pk}, RULES)
    recon = all(sum(r["trace"].values()) == r["n"] for r in full.values())
    out.append(
        _line(
            "Z1 trace reconciles",
            recon,
            "every counted unit at one stage, the sum equal to the units counted",
        )
    )
    return out


def z2() -> list[tuple[str, bool]]:
    """C2: the manifest's counts equal CARD 4 / 10; the item audit fires on planted defects; keyer files are blind."""
    out = []
    for g, lk, want in ((32, 40, 808), (32, 56, 949), (60, 40, 1054), (60, 56, 1195)):
        sl = M.wave1("z2", genuine_n=g, look_n=lk)
        out.append(
            _line(
                f"Z2 manifest {g}/{lk}",
                len(sl) == want and not M.check(sl, genuine_n=g, look_n=lk),
                f"{len(sl)} slots (CARD 4: {want})",
            )
        )
    c = M.canary("z2c")
    w = set(s.slot for s in M.wave1("z2"))
    out.append(
        _line(
            "Z2 canary manifest",
            not M.check(c) and not (set(s.slot for s in c) & w),
            "40 slots, every look-alike class once a language, disjoint ids",
        )
    )
    by = M.by_id(c)
    good = [written(s) for s in c]
    res = A.audit_wave(good, by, script_detector)
    out.append(
        _line(
            "Z2 audit of sound records",
            res["failed"] == 0,
            f"{res['passed']} of {res['records']} pass",
        )
    )
    plants_: list[tuple[str, Callable[[dict], None]]] = [
        ("value not in passage", lambda r: r["docs"][0]["facts"][0].update(value_raw="999 zz")),
        (
            "thing not named",
            lambda r: r["docs"][1].update(
                text=r["docs"][1]["text"].replace(r["thing"]["name"], "it")
            ),
        ),
        ("language not as declared", lambda r: r["docs"][0].update(language="ru")),
        (
            "key not the class's",
            lambda r: r["key"].update(
                verdict="genuine" if r["key"]["verdict"] == "look_alike" else "look_alike"
            ),
        ),
        ("ranks", lambda r: r["docs"][0].update(source_kind="chat")),
        (
            "value twice",
            lambda r: r["docs"][0].update(
                text=r["docs"][0]["text"] + " " + r["docs"][0]["facts"][0]["value_raw"]
            ),
        ),
    ]
    for name, f in plants_:
        bad = json.loads(json.dumps(good))
        f(bad[0])
        r = A.audit_wave(bad, by, script_detector)
        out.append(
            _line(
                f"Z2 audit fires: {name}",
                bool(r["by_slot"][c[0].slot]) and r["failed"] == 1,
                f"{r['failed']} failed",
            )
        )
    dup = json.loads(json.dumps(good))
    dup[1]["docs"][0]["text"] = dup[0]["docs"][0]["text"]
    r = A.audit_wave(dup, by, script_detector)
    out.append(_line("Z2 audit fires: passage twice", r["failed"] >= 1, f"{r['failed']} failed"))
    out.append(
        _line(
            "Z2 plant edit only its span",
            A.plant_edit_ok("ab 12 cd", "ab 15 cd", 3, 5, "15") == []
            and A.plant_edit_ok("ab 12 cd", "xb 15 cd", 3, 5, "15") != [],
            "a clean edit passes, an edit outside the span fails",
        )
    )
    cases = {r["slot"]: r for r in good}
    sh, _ = ST.keyer_shards(c, cases, read_salt="z2k", prefix="ck", size=K.CANARY_KEYER_SHARD)
    leaks = sum(len(ST.keyer_leaks([b for _u, b in units], list(by))) for _sid, _l, units in sh)
    out.append(
        _line(
            "Z2 keyer files blind",
            leaks == 0 and len(sh) == 4 and all(len(x[2]) == 8 for x in sh),
            f"{leaks} key fields, class tokens or slot ids in {len(sh)} keyer shards",
        )
    )
    planted = ST.keyer_leaks(
        [ST.jline({"item": "x", "verdict": "genuine"}), ST.jline({"text": c[0].slot})], list(by)
    )
    out.append(
        _line(
            "Z2 keyer grep catches a planted leak",
            len(planted) == 2,
            f"{len(planted)} found of 2 planted",
        )
    )
    return out


def z3_stub() -> list[tuple[str, bool]]:
    """C3 with the scorer's own controls on synthetic units at the planned n: every control reads as owed; a truncation
    known-bad (bad acts only in the surplus) leaves the verdict where the first n put it."""
    out = []
    slots = M.wave1("z3")
    box = [s for s in slots if s.part in ("box",) and s.lang_a == "en"]
    units, key = units_for(box, {})
    p, pk = plants("en", 32)
    text, broken = S.report(units + p, {**key, **pk}, RULES, arm="stub")
    c3 = [x for x in text.splitlines() if x.startswith("C3 ")]
    out.append(
        _line(
            "Z3 controls read as owed (ALL, NONE, KEY-REPLAY)",
            not broken and len(c3) == 18,
            f"{len(c3)} control lines, proof {'broken' if broken else 'whole'}",
        )
    )
    p2, pk2 = plants("en", 40, set_aside=tuple(range(32, 40)))
    r = S.read_all(p2, pk2, RULES)[("E-3", "en")]
    out.append(
        _line(
            "Z3 truncation: set-asides only in the surplus",
            r["word"] == "MET" and r["surplus_hits"] == 8,
            f"{r['hits']} of {r['n']}, surplus {r['surplus']} with {r['surplus_hits']}",
        )
    )
    p3, pk3 = plants("en", 32, set_aside=(0, 1, 2))
    r3 = S.read_all(p3, pk3, RULES)[("E-3", "en")]
    out.append(
        _line(
            "Z3 a bad candidate reads NOT MET",
            r3["word"] == "NOT MET",
            f"{r3['hits']} of {r3['n']} set aside",
        )
    )
    s3 = KM.canary_check(
        {x: {"verdict": "genuine"} for x in "abc"},
        {x: {"verdict": "look_alike"} for x in "abc"},
        list("abc"),
    )
    out.append(_line("Z3 canary stop rule stops at 3 splits", s3["verdict"] == "STOP", s3["line"]))
    return out


OWED = [
    "Z0 B-0 census: OWED (needs the clone of the finished store after the link tail; census.py built, not run)",
    "Z3 OFF arm 0 rows / 0 calls / 0 jobs: OWED (P1 drivers)",
    "Z3 T-B known-bads (producer off for the second ingest; partner read limited to the new document) and the keyed stub: OWED (P1)",
    "Z3 AS-BUILT against P1 on G-SCOPED fixtures: OWED (P1b)",
]


def run(out: Path | None) -> int:
    rows = z1() + z2() + z3_stub()
    lines = (
        [f"ZERO-COST {K.KIT_REV} (EVAL.07; synthetic fixtures, no model, no database)"]
        + [x for x, _ok in rows]
        + OWED
    )
    bad = sum(1 for _x, ok in rows if not ok)
    lines.append(
        f"ZERO-COST SUMMARY: {len(rows) - bad} of {len(rows)} checks clean, {bad} not; owed {len(OWED)}"
    )
    text = "\n".join(lines) + "\n"
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    print(text, end="")
    return 1 if bad else 0
