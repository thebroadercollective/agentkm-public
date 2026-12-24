"""M12 KIT, THE XC3 NAMES ROUND'S REHEARSALS (B-NAMES; DESIGN-XC3 2.8; BG.15's cheap dry run): an xc3 rehearsal root
driven END TO END by the kit's own verbs (rubric, freeze, stage-canary, meter, collect, stage-reissue / stage-third,
consolidate, canary-check, stage-main, score) on SYNTHESIZED reader outputs and transcripts (R-139-13: outputs, never
manipulated inputs). No model, no dispatch, no label of record is written; the root carries the REHEARSAL mark.

THE TWO WORLDS
  real       the material of record: the draw (6fb3afaa) and manifest of record, the Leg R runs T1, X, T2 of record,
             STAND-INS for the candidates (A = X's run, B = T1's, C = T2's: their outputs exist now, DESIGN-XC3 0.3), the
             M12 round of record as the record (its labels, m12.json, freeze; read only); blocks S and H of record.
             Passages are corpus text: they stay under the rehearsal root's local-only/ (LANE.09).
  synthetic  the M12 kit's own rehearsal world (rehearse.build_world through rehearse's "agree" case, 5 chunks a
             document so that a held-out block fits past the record's n) is the RECORD; T2 = T1's side file plus two
             invented surfaces a chunk; every arm a stand-in (A = X, B = T1, C absent); block H = the record's n + 2
             to the order's end.
Block H's surfaces carry no label of record: every one is a new surface to the readers below.
THE READERS: a surface of the record gets, in each slot, ITS READ OF RECORD (so the trigger re-owes exactly the third
reads of record); a new surface gets a seeded truth letter (G on 0.3 of them, else N; type none) in slots 1 and 3, and
in slot 2 the truth flipped N <-> G on a seeded 0.15 of them (third reads spent: w3 units); every plant its truth
letter, unless the case says otherwise. One synthesized transcript a shard (rehearse.Readers').
THE CASES and the word each must read:
  xc3-anchor            ANCHOR EQUAL       (real) the regression door EQUAL; CONSISTENCY 1.0 in every language and map;
                                           at w3 = 1 on PRIMARY, block S, under R4's handle rule, T1's NN_all and X's
                                           FH, LH and TA equal the record's T_nn, FH, LH and type agreement (the
                                           six-run pool moves NR and HR only)
  xc3-drift             DRIFT FLAGGED      (real) slots 1 and 2 both flip 0.2 of the record's surfaces: the strict
                                           CONSISTENCY under 0.90 in en and ru, the remedy named; PRIMARY unmoved
  xc3-plants-miss       KNOWN-ANSWER STOP  (real) every plant answered wrong: the canary's instrument stop (A-5)
  xc3-stub              STUB READ          (real, B = the runs' lane's stub dry run of D-1523 read as a REAL arm: its
                                           run.json says xp2b; r1 2.8 "runs") read by the pinned loader; the chain and
                                           the door hold; the stub ran two SYNTHETIC documents, so every drawn
                                           document reads "missing" for B and 1.5's drop rule empties the common set
  xc3-synth-anchor      ANCHOR EQUAL       (synthetic) as xc3-anchor
  xc3-synth-drift       DRIFT FLAGGED      (synthetic) as xc3-drift, 0.5 of the record's surfaces
  xc3-synth-plants-miss KNOWN-ANSWER STOP  (synthetic) as xc3-plants-miss
Prints counts and words only; every output says NOT OF RECORD.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import gates as G
from m12kit import rehearse as R
from m12kit import state as ST
from m12kit import xc3 as X3

XC3_CASES: dict[str, dict[str, Any]] = {
    "xc3-anchor": {"expect": "ANCHOR EQUAL", "world": "real"},
    "xc3-drift": {"expect": "DRIFT FLAGGED", "world": "real", "drift": 0.2},
    "xc3-plants-miss": {"expect": "KNOWN-ANSWER STOP", "world": "real", "plants_wrong": True},
    "xc3-stub": {"expect": "STUB READ", "world": "real", "stub_b": True},
    "xc3-synth-anchor": {"expect": "ANCHOR EQUAL", "world": "synthetic"},
    "xc3-synth-drift": {"expect": "DRIFT FLAGGED", "world": "synthetic", "drift": 0.5},
    "xc3-synth-plants-miss": {
        "expect": "KNOWN-ANSWER STOP",
        "world": "synthetic",
        "plants_wrong": True,
    },
}
#: DESIGN-XC3 r1 2.8 "runs": the runs' lane's stub dry run of D-1523 (arm B, xp2b, adapter stub; two documents): the
#: kit's pinned loader must read a candidate run as the runner writes it
STUB_B = Path(
    "/home/user/km-runs/s146/xc3/arms/dry/local-only/R-xp2b/local-only/R-X/20261208T180450Z-c7d73f-X"
)
NEW_G_SHARE = 0.3
#: the synthetic world's chunks a document (rehearse's 3 gives 30 a language: no room past the record's n for block H)
SYNTH_CHUNKS = 5
SPLIT_SHARE = 0.15
SEED = "xc3-m12kit-rehearsal-1"
FLIP = {"N": "G", "G": "N", "H": "N", "V": "N", "O": "N", "U": "N"}


# ================================================================================================== the worlds
def _record_reads(path: Path) -> dict[tuple[str, str], list[dict[str, Any]]]:
    doc = K.read_json(path)
    return {
        (str(r["chunk_id"]), str(r["surface"])): [dict(x) for x in r["reads"]]
        for r in doc.get("units") or []
    }


def real_world(root: Path, stub_b: bool = False) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """XC3-ARMS.json of the real material (T1, T2, X of record; A, B, C stand-ins, or B the runs' lane's stub dry run
    read as a real arm: its run.json says xp2b); returns the record's reads."""
    arms = {
        "T1": {"dir": str(X3.RECORD_DIRS["T1"])},
        "T2": {"dir": str(X3.RECORD_DIRS["T2"])},
        "X": {"dir": str(X3.RECORD_DIRS["X"])},
        "A": {"dir": str(X3.RECORD_DIRS["X"]), "stand_in": True},
        "B": {"dir": str(STUB_B)}
        if stub_b
        else {"dir": str(X3.RECORD_DIRS["T1"]), "stand_in": True},
        "C": {"dir": str(X3.RECORD_DIRS["T2"]), "stand_in": True},
    }
    doc = X3.config_doc(arms, note="rehearsal: the material of record, A / B / C stand-ins")
    K.write_text(Path(root) / X3.ARMS_FILE, K.dumps(doc))
    return _record_reads(X3.RECORD_LABELS)


def synthetic_world(
    root: Path, env: G.Env
) -> tuple[dict[tuple[str, str], list[dict[str, Any]]], list[str]]:
    """The M12 kit's own rehearsal world read through its "agree" case is the RECORD (labels, m12.json, freeze); T2 =
    T1 plus two invented surfaces a chunk; every arm a stand-in (C absent). Returns (the record's reads, lines)."""
    rec_root = Path(root) / "m12-record"
    chunks = R.CHUNKS
    R.CHUNKS = (
        SYNTH_CHUNKS  # room for a held-out block past the record's n (r1 2.2), this world only
    )
    try:
        word, _lines = R.run_case(rec_root, "agree", env)
    finally:
        R.CHUNKS = chunks
    if word != R.CASES["agree"]["expect"]:
        raise K.Refused(f"rehearsal: the synthetic record read {word}, not M12 GAIN")
    rlo = rec_root / "local-only"
    mat = K.read_json(rlo / G.REHEARSAL_MATERIAL)
    t1, x = Path(mat["t1"]), Path(mat["x"])
    t2 = K.local_only(Path(root)) / "material-xc3" / "rehearsal-xc3-T2"
    rows = []
    for row in K.read_jsonl(t1 / f"{G.run_id(t1)}.side.jsonl"):
        r2 = dict(row) | {"run": "T2"}
        chunks = []
        for ch in row["chunks"]:
            c = str(ch["chunk_id"])
            extra = [
                {"surface": f"Novaname{c}", "kind": "named", "coarse_type": "organization"},
                {"surface": f"novathing{c}", "kind": "named", "coarse_type": None},
            ]
            chunks.append(dict(ch) | {"entities": [*ch["entities"], *extra]})
        rows.append(r2 | {"chunks": chunks})
    rid = "rehearsal-xc3-T2"
    K.write_json(
        t2 / "run.json", {"run_id": rid, "run": "T2", "adapter": "rehearsal", "of_record": False}
    )
    K.write_jsonl(t2 / f"{rid}.side.jsonl", rows)
    arms = {
        "T1": {"dir": str(t1), "stand_in": True},
        "T2": {"dir": str(t2), "stand_in": True},
        "X": {"dir": str(x), "stand_in": True},
        "A": {"dir": str(x), "stand_in": True},
        "B": {"dir": str(t1), "stand_in": True},
        "C": {"absent": "rehearsal: an arm whose legs could not run"},
    }
    doc = X3.config_doc(arms, note="rehearsal: the M12 kit's synthetic world as the record")
    doc["record"] = {
        "labels": str(rlo / "labels" / "labels.json"),
        "m12": str(rlo / "score" / "m12.json"),
        "freeze": str(rlo / "frozen" / "freeze.json"),
    }
    doc["material"] = {"draw": str(mat["draw"]), "manifest": str(mat["frames"])}
    n_rec = max(int(v) for v in (K.read_json(rlo / "score" / "m12.json").get("n") or {}).values())
    order = min(len(b["order"]) for b in K.read_json(mat["draw"])["by_language"].values())
    if order - (n_rec + 2) < 2:
        raise K.Refused("rehearsal: the synthetic world leaves no room for a held-out block")
    doc["block_h"] = [n_rec + 2, order]
    K.write_text(Path(root) / X3.ARMS_FILE, K.dumps(doc))
    return _record_reads(rlo / "labels" / "labels.json"), [
        "XC3 REHEARSAL synthetic record: M12 GAIN"
    ]


# ================================================================================================== the readers
class Readers(R.Readers):
    """The xc3 rehearsal's synthesized readers: the record's reads replayed on its surfaces, a seeded truth (with a
    seeded split in slot 2) on the new ones, the case's damage; rehearse.Readers' outputs and transcripts."""

    def __init__(
        self,
        root: Path,
        case: str,
        env: G.Env,
        record: Mapping[tuple[str, str], Sequence[Mapping[str, Any]]],
    ) -> None:
        from xprompt import synth as SY

        self.root, self.case, self.env = Path(root), case, env
        self.spec = XC3_CASES[case]
        self.key = env.kit.units.label_key(G.units_doc(root))
        self.record = record
        self.plants = {
            (str(p["uid"]), str(p["items"][0]["sid"])): str(p["truth"]) for p in G.plant_pool(root)
        }
        self.tx = K.local_only(root) / "transcripts"
        self.malformed_done = False
        self.canary_bytes = 0
        old = sorted(f"{u}\x1f{s}" for (u, s), v in self.key.items() if (v[0], v[1]) in record)
        new = sorted(f"{u}\x1f{s}" for (u, s), v in self.key.items() if (v[0], v[1]) not in record)

        def pick(keys: list[str], share: float, tag: str) -> set[tuple[str, str]]:
            if not keys or not share:
                return set()
            return {
                (k.split("\x1f", 1)[0], k.split("\x1f", 1)[1])
                for k in SY.choose(keys, share, SEED, tag)
            }

        self.new_g = pick(new, NEW_G_SHARE, "new-g")
        self.split = pick(new, SPLIT_SHARE, "split")
        self.drift = pick(old, float(self.spec.get("drift") or 0.0), "drift")
        self.answers = {
            k: "N" for k in self.key
        }  # rehearse.Readers' item set (its malformed path reads it)

    def answer_fn(self, slot: int, kind: str) -> Callable[[str, str], tuple[str, str] | None]:
        wrong = bool(self.spec.get("plants_wrong"))

        def ans(uid: str, sid: str) -> tuple[str, str] | None:
            if (uid, sid) in self.plants:
                t = self.plants[(uid, sid)]
                return (("U" if t != "U" else "N") if wrong else t, "none")
            k = self.key.get((uid, sid))
            if k is None:
                return None
            rec = self.record.get((k[0], k[1]))
            if rec is not None:
                r = rec[slot - 1] if slot <= len(rec) else rec[0]
                letter, typ = str(r["kind"]), str(r["type"])
                if (uid, sid) in self.drift and slot in (1, 2):
                    letter = FLIP[letter]
                return letter, typ
            t = "G" if (uid, sid) in self.new_g else "N"
            if slot == 2 and (uid, sid) in self.split:
                t = FLIP[t]
            return t, "none"

        return ans


# ================================================================================================== the anchor
def anchor_checks(root: Path, out: Mapping[str, Any]) -> list[str]:
    """What differs from the record at w3 = 1 on PRIMARY, block S, over the full six-run pool and under R4's rule (the
    card's): T1's NN_all against the record's T_nn, X's FH_R4 / LH against its FH / LH (both maps), X's TA_R4 against
    its type agreement (k, n, rate). Empty = equal."""
    rnd = X3.load_round(root)
    rec = K.read_json(rnd.record_m12).get("by_language") or {}
    figs = out["figures"]["S"]["PRIMARY"]["w3=1"]
    bad: list[str] = []

    def same(path: str, mine: Mapping[str, Any], want: Mapping[str, Any]) -> None:
        for f in ("k", "n", "rate"):
            a, b = mine.get(f), want.get(f)
            if (a is None) != (b is None) or (a is not None and float(a) != float(b)):
                bad.append(f"{path}.{f}")

    for lang, rl in sorted(rec.items()):
        for mp, want in (("clause", rl), ("strict", rl.get("strict") or {})):
            same(f"{lang}.{mp}.T1.NN_all", figs["T1"][lang][mp]["NN_all"], want.get("T_nn") or {})
            same(f"{lang}.{mp}.X.FH", figs["X"][lang][mp]["FH_R4"], want.get("FH") or {})
            same(f"{lang}.{mp}.X.LH", figs["X"][lang][mp]["LH"], want.get("LH") or {})
        same(f"{lang}.X.TA", figs["X"][lang]["TA_R4"], rl.get("type_agreement") or {})
    return bad


def _word(root: Path, out: Mapping[str, Any] | None, rc: int, lines: list[str], case: str) -> str:
    if out is None:
        return "NAMES STOP" if rc == 3 else "NAMES REFUSED"
    if out["regression_door"]["word"] != "EQUAL":
        return "DOOR DIFFERS"
    if XC3_CASES[case].get("stub_b"):
        b = out["arms"]["B"]
        held = sum(int(c["common_complete"]) for c in out["documents"].values())
        miss = sum(
            int(c["dropped_by_arm"].get("B", {}).get("missing", 0))
            for c in out["documents"].values()
        )
        drawn = sum(int(c["drawn"]) for c in out["documents"].values())
        lines.append(
            f"XC3 REHEARSAL stub: arm B read from the runs' lane's stub run (variant {b['variant']}, stand-in "
            f"{b['stand_in']}); its documents are the stub's synthetic ones: {miss} of {drawn} drawn documents read "
            f"missing for B, {held} complete in every arm (the drop rule of 1.5 exercised; no anchor read)"
        )
        ok = (
            b["variant"] == "xp2b"
            and not b["stand_in"]
            and "B" in out["figures"]["S"]["PRIMARY"]["w3=0.5"]
            and miss + held == drawn
        )
        return "STUB READ" if ok else "STUB NOT READ"
    bad = anchor_checks(root, out)
    lines.append(
        f"XC3 REHEARSAL anchor (w3 1, PRIMARY, block S, the six-run pool, R4): {'EQUAL' if not bad else 'DIFFERS'} "
        f"on T1 NN_all = T_nn, X FH, LH, TA (both maps, every language){'' if not bad else ': ' + ', '.join(bad)}"
    )
    flagged = sorted(
        lang for lang, s in (out.get("primary_set_by_language") or {}).items() if s == "ROUND-2"
    )
    cons_one = all(
        c.get("rate") == 1.0 for per in out["consistency"].values() for c in per.values()
    )
    if bad:
        return "ANCHOR DIFFERS"
    if XC3_CASES[case].get("drift"):
        return "DRIFT FLAGGED" if flagged == ["en", "ru"] else f"DRIFT NOT FLAGGED ({flagged})"
    return "ANCHOR EQUAL" if cons_one and not flagged else "CONSISTENCY BELOW 1"


# ================================================================================================== the driver
def run_case(root: Path, case: str, env: G.Env | None = None) -> tuple[str, list[str]]:
    """One xc3 case in an EMPTY (or absent) root. Returns (the word it read, its lines)."""
    from m12kit import canary

    if case not in XC3_CASES:
        raise K.Refused(f"rehearsal: no xc3 case {case!r} (one of {', '.join(XC3_CASES)})")
    root = Path(root)
    if root.exists() and any(root.iterdir()):
        raise K.Refused("rehearsal: the root is not empty (a rehearsal root is made once)")
    root.mkdir(parents=True, exist_ok=True)
    (root / K.REHEARSAL_MARK).write_text(
        f"rehearsal {case}: synthesized reader outputs, never dispatched\n", encoding="utf-8"
    )
    env = env if env is not None else G.Env()
    lines: list[str] = [G.REHEARSAL_NOTE]
    if XC3_CASES[case]["world"] == "real":
        record = real_world(root, bool(XC3_CASES[case].get("stub_b")))
    else:
        record, wl = synthetic_world(root, env)
        lines += wl
    try:
        lines += G.rubric(root, env)
        lines += G.freeze(root, env)
        rd = Readers(root, case, env, record)
        sl, out = G.stage_canary(root, env)
        lines += sl + G.stage_lines(out)
        rd.canary_bytes = sum(int(m["bytes"]) for w in out for m in w["manifests"])
        rd.read(out)
        R._settle(root, env, rd, lines)  # noqa: SLF001 - the kit rehearsal's own settle loop
        _doc, cl = G.consolidate(root, env)
        lines += cl
        _c, kl, held = canary.check(root, env)
        lines += kl
        if held:
            return (
                "KNOWN-ANSWER STOP" if ST.HOLD_KNOWN_ANSWERS in ST.load(root)["holds"] else "HOLD"
            ), lines
        sl, out = G.stage_main(root, env)
        lines += sl + G.stage_lines(out)
        rd.read(out)
        R._settle(root, env, rd, lines)  # noqa: SLF001
        _doc, cl = G.consolidate(root, env)
        lines += cl
        from xc3 import names

        names_out, nl, rc = names.score_round(root)
        lines += nl
        return _word(root, names_out, rc, lines, case), lines
    except G.Stop as exc:
        lines.append(f"STOP: {exc}")
        return "STOP", lines
