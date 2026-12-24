"""M12 KIT REHEARSALS (B3; CONTRACT-S3A section 6 ``rehearse --root R [--case ...]``): a rehearsal root driven END TO
END by the kit's own verbs on SYNTHESIZED material and SYNTHESIZED reader outputs and transcripts (R-139-13: outputs,
never manipulated inputs). No model, no dispatch, no label of record; every root carries the REHEARSAL mark (B2's
collector skips the audit there and nothing else).

THE WORLD (synthetic, truth by construction): four languages, 10 documents of 3 chunks each (30 chunks a language,
over m12.chunks_min_per_language), each chunk a long synthetic passage with two invented NAMES (truth N) and two
invented common nouns (truth G). T1 lists all four as named entities; X lists the names named and the nouns generic.
So T_nn 0.5, FH 0, LH 0 on 60 generic entries a language, NR equal: M12 reads GAIN and S3 "M12 GAIN".
THE READERS: every read is the truth (type none), every plant its truth letter, unless the case says otherwise; one
synthesized transcript a shard read (billed = the shard's bytes x 1.2), metered by the meter of record.
THE CASES and the word each must read:
  agree        M12 GAIN    (no split, no third read)
  splits       M12 GAIN    (read 2 flips 0.15 of the items N <-> G: third reads spent, the finals equal the truth)
  malformed    M12 GAIN    (the canary's first slot-1 shard carries every refused line class: re-issued, then read)
  plants-miss  KNOWN-ANSWER STOP  (every plant answered wrong: the canary's known answers miss beyond the ROWS kit's
               stop rule, an EVAL.32 STOP before any main wave; A-5)
  tnn-low      HOLD        (T1 lists no non-name in en: the canary's T_nn 0 in en, OQ-L3 and the hold)
  spend-stop   SPEND STOP  (the canary's transcripts bill 9,000,000 tokens: the third-read wave's door stops, G5)
  skip-canary-check  REFUSED AT SIZE AND STAGE-MAIN  (F-M1: the tnn-low and plants-miss worlds, canary-check skipped,
               consolidate skipped or run: size and stage-main each refuse on the canary's state re-read from its files)
A rehearsal root skips G1 and G3 (A-18) and every line it prints says "NOT OF RECORD: rehearsal (G1 / G3 not
applied)". Prints counts and words only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import door as D
from m12kit import gates as G
from m12kit import state as ST

CASES: dict[str, dict[str, Any]] = {
    "agree": {"expect": "M12 GAIN"},
    "splits": {"expect": "M12 GAIN", "flip": 0.15},
    "malformed": {"expect": "M12 GAIN", "malformed": True},
    "plants-miss": {"expect": "KNOWN-ANSWER STOP", "plants_wrong": True},
    "tnn-low": {"expect": "HOLD", "tnn_low": "en"},
    "spend-stop": {"expect": "SPEND STOP", "flip": 0.15, "canary_billed": 9_000_000},
    # F-M1: the reviewer's probe: the tnn-low and plants-miss worlds with canary-check skipped (consolidate skipped
    # too, or run): size AND stage-main must refuse on the canary's state
    "skip-canary-check": {
        "expect": "REFUSED AT SIZE AND STAGE-MAIN",
        "worlds": ("tnn-low", "plants-miss"),
        "modes": ("skip-consolidate", "consolidate-only"),
    },
}
LANGS = ("en", "ru", "zh", "fa")
DOCS, CHUNKS = 10, 3
PASSAGE_CHARS = 20_000
BILLED_PER_BYTE = 1.2
FLIP_SEED = "xb2-m12kit-rehearsal-1"
MAX_ROUNDS = 6


# ================================================================================================== the world
def _passage(lang: str, d: int, c: int, surfaces: Sequence[str]) -> str:
    head = f"Rehearsal passage {lang} {d} {c} mentions {', '.join(surfaces)}. "
    filler = f"synthetic filler {lang} {d} {c} "
    return head + filler * max(1, (PASSAGE_CHARS - len(head)) // len(filler))


def build_world(root: Path, case: str) -> dict[tuple[str, str], str]:
    """Write the rehearsal material (frames, draw, T1 / X runs, S2) under <root>/local-only/material and its
    rehearsal-material.json; returns the truth {(chunk_id, surface): letter}."""
    from xprompt import m12
    from xprompt import margins as MG

    lo = K.local_only(root)
    md = lo / "material"
    tnn_low = CASES[case].get("tnn_low")
    truth: dict[tuple[str, str], str] = {}
    docs: dict[str, Any] = {}
    side: dict[str, list[dict[str, Any]]] = {"T1": [], "X": []}
    for lang in LANGS:
        for d in range(DOCS):
            doc_id = f"rh-{lang}-{d:02d}"
            chunks, t_chunks, x_chunks = [], [], []
            for c in range(CHUNKS):
                cid = f"{doc_id}-{c}"
                names = [f"Zentrix{lang.upper()}{d}{c}{j}" for j in range(2)]
                nouns = [f"gadget{lang}{d}{c}{j}" for j in range(2)]
                truth |= {(cid, s): "N" for s in names} | {(cid, s): "G" for s in nouns}
                text = _passage(lang, d, c, names + nouns)
                chunks.append(
                    {
                        "chunk_id": cid,
                        "language": lang,
                        "seq": c,
                        "section": f"Rehearsal > Part {c}",
                        "text": text,
                        "char_start": 0,
                        "char_end": len(text),
                        "plurality": None,
                    }
                )
                t_list = names if tnn_low == lang else names + nouns
                t_chunks.append(
                    {
                        "chunk_id": cid,
                        "entities": [
                            {"surface": s, "kind": "named", "coarse_type": "organization"}
                            for s in t_list
                        ],
                    }
                )
                x_chunks.append(
                    {
                        "chunk_id": cid,
                        "entities": [
                            {"surface": s, "kind": "named", "coarse_type": "organization"}
                            for s in names
                        ]
                        + [{"surface": s, "kind": "generic", "coarse_type": None} for s in nouns],
                    }
                )
            docs[doc_id] = {"language": lang, "chunks": chunks}
            side["T1"].append(
                {"run": "T1", "unit_id": doc_id, "language": lang, "chunks": t_chunks}
            )
            side["X"].append({"run": "X", "unit_id": doc_id, "language": lang, "chunks": x_chunks})
    frames = md / "frames.json"
    K.write_json(
        frames, {"schema": "xp-frames/1", "source": "rehearsal (synthetic)", "documents": docs}
    )
    rules = MG.load_rules(K.RULES)
    K.write_json(md / "draw.json", m12.s0_draw(rules, frames))
    runs = {}
    for role in ("T1", "X"):
        rid = f"rehearsal-{case}-{role}"
        rd = md / rid
        K.write_json(
            rd / "run.json",
            {"run_id": rid, "run": role, "adapter": "rehearsal", "of_record": False},
        )
        K.write_jsonl(rd / f"{rid}.side.jsonl", side[role])
        runs[role] = rd
    s2 = md / "s2-verdict.json"
    K.write_json(
        s2, {"schema": "xp-verdict/1", "stage": "S2", "word": G.S2_WORD, "of_record": False}
    )
    K.write_json(
        lo / G.REHEARSAL_MATERIAL,
        {
            "schema": G.REHEARSAL_MATERIAL_SCHEMA,
            "draw": str(md / "draw.json"),
            "frames": str(frames),
            "t1": str(runs["T1"]),
            "x": str(runs["X"]),
            "s2": str(s2),
        },
    )
    return truth


# ================================================================================================== the readers
class Readers:
    """The synthesized readers of one rehearsal root: truth answers, the case's damage, one transcript a shard."""

    def __init__(
        self, root: Path, case: str, truth: Mapping[tuple[str, str], str], env: G.Env
    ) -> None:
        self.root, self.case, self.env = Path(root), case, env
        self.spec = CASES[case]
        udoc = G.units_doc(root)
        key = env.kit.units.label_key(udoc)
        self.answers = {k: truth[(c, s)] for k, (c, s, _lang) in key.items()}
        self.plants = {
            (str(p["uid"]), str(p["items"][0]["sid"])): str(p["truth"]) for p in G.plant_pool(root)
        }
        self.tx = K.local_only(root) / "transcripts"
        self.malformed_done = False
        self.canary_bytes = 0

    def flips(self, tag: str) -> set[tuple[str, str]]:
        from xprompt import synth as SY

        share = float(self.spec.get("flip") or 0.0)
        if not share:
            return set()
        keys = [f"{u}\x1f{s}" for u, s in sorted(self.answers)]
        return {
            (x.split("\x1f", 1)[0], x.split("\x1f", 1)[1])
            for x in SY.choose(keys, share, FLIP_SEED, tag)
        }

    def answer_fn(self, slot: int, kind: str) -> Callable[[str, str], tuple[str, str] | None]:
        flips = (
            self.flips(f"{kind}-slot{slot}") if slot == 2 and kind in ("canary", "main") else set()
        )
        wrong = bool(self.spec.get("plants_wrong"))

        def ans(uid: str, sid: str) -> tuple[str, str] | None:
            if (uid, sid) in self.plants:
                t = self.plants[(uid, sid)]
                return (("U" if t != "U" else "N") if wrong else t, "none")
            t = self.answers.get((uid, sid))
            if t is None:
                return None
            if (uid, sid) in flips:
                t = {"N": "G", "G": "N"}.get(t, t)
            return (t, "none")

        return ans

    def read(self, out: Sequence[Mapping[str, Any]]) -> None:
        """Write every staged wave's synthesized outputs and one transcript a shard."""
        for w in out:
            ans = self.answer_fn(int(w["slot"]), str(w["kind"]))
            for i, m in enumerate(w["manifests"]):
                first = w["kind"] == "canary" and int(w["slot"]) == 1 and i == 0
                if self.spec.get("malformed") and first and not self.malformed_done:
                    self.write_malformed(m, ans)
                    self.malformed_done = True
                else:
                    D.write_outputs(m, ans)
                self.transcript(m, self.billed(m, w))

    def billed(self, m: Mapping[str, Any], w: Mapping[str, Any]) -> int:
        target = self.spec.get("canary_billed")
        if target and w["kind"] == "canary":
            total = self.canary_bytes or int(m["bytes"])
            return int(target) * int(m["bytes"]) // max(1, total)
        return int(int(m["bytes"]) * BILLED_PER_BYTE)

    def transcript(self, m: Mapping[str, Any], billed: int) -> None:
        rows = [
            {
                "type": "user",
                "message": {"content": str(m["prompt_path"])},
                "timestamp": "2026-12-08T00:00:00Z",
            },
            {
                "type": "assistant",
                "message": {
                    "id": f"msg-{m['shard_id']}",
                    "usage": {
                        "input_tokens": billed - billed // 10,
                        "output_tokens": billed // 10,
                        "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": 0,
                    },
                    "content": [],
                },
            },
        ]
        K.write_jsonl(self.tx / f"{m['shard_id']}.jsonl", rows)

    def write_malformed(
        self, m: Mapping[str, Any], ans: Callable[[str, str], tuple[str, str] | None]
    ) -> None:
        """Every refused line class on the first real items of the shard (the rest read right)."""
        good: list[str] = []
        bad: list[str] = []
        real = [
            (str(r["uid"]), str(it["sid"]))
            for r in D.read_input(m)
            for it in r["items"]
            if (str(r["uid"]), str(it["sid"])) in self.answers
        ]
        hit = real[:6]
        for r in D.read_input(m):
            for it in r["items"]:
                k = (str(r["uid"]), str(it["sid"]))
                a = ans(*k)
                if a is None or k in hit:
                    continue
                good.append(
                    json.dumps({"uid": k[0], "sid": k[1], "kind": a[0], "type": a[1], "why": "ok"})
                )
        if len(hit) == 6:
            (u0, s0), (u1, s1), (u2, s2), (u3, s3), (u4, s4), (u5, s5) = hit
            bad = [
                "not json at all",
                json.dumps([u0, s0]),
                json.dumps(
                    {"uid": u1, "sid": s1, "kind": "N", "type": "none", "why": "x", "extra": 1}
                ),
                json.dumps({"uid": u2, "sid": s2, "kind": "Q", "type": "none", "why": "x"}),
                json.dumps({"uid": u3, "sid": s3, "kind": "N", "type": "thing", "why": "x"}),
                json.dumps({"uid": u4, "sid": s4, "kind": "N", "type": "none", "why": "x"}),
                json.dumps({"uid": u4, "sid": s4, "kind": "G", "type": "none", "why": "x"}),
                json.dumps(
                    {"uid": "u000000000000", "sid": s5, "kind": "N", "type": "none", "why": "x"}
                ),
            ]
        K.write_text(m["output_path"], "".join(f"{ln}\n" for ln in good + bad))


# ================================================================================================== the driver
def _settle(root: Path, env: G.Env, rd: Readers, lines: list[str]) -> None:
    """Meter, then stage-and-read every owed third read and re-issue until nothing is owed."""
    for _ in range(MAX_ROUNDS):
        _ok, ml = G.meter(root, env, [rd.tx])
        lines += ml
        _f, cl = G.collect(root, env)
        lines += cl
        staged = False
        for kind in ("reissue", "third"):
            sl, out = G.stage_owed(root, env, kind)
            lines += sl + G.stage_lines(out)
            if out:
                rd.read(out)
                staged = True
                break
        if not staged:
            return
    raise K.Refused("rehearsal: owed reads did not settle")


def _canary_phase(root: Path, world: str, env: G.Env, lines: list[str]) -> Readers:
    """A fresh root of ``world``: rubric, freeze, the canary staged and read, its third reads and re-issues settled."""
    truth = build_world(root, world)
    lines += G.rubric(root, env)
    lines += G.freeze(root, env)
    rd = Readers(root, world, truth, env)
    sl, out = G.stage_canary(root, env)
    lines += sl + G.stage_lines(out)
    rd.canary_bytes = sum(int(m["bytes"]) for w in out for m in w["manifests"])
    rd.read(out)
    _settle(root, env, rd, lines)
    return rd


def _skip_canary_check(root: Path, env: G.Env, lines: list[str]) -> str:
    """F-M1's probe as a case: each world and mode in its own sub-root; canary-check is never run; size, then
    stage-main (n set as size would), must each refuse on the canary's state."""
    spec = CASES["skip-canary-check"]
    refused = 0
    total = 0
    for world in spec["worlds"]:
        for mode in spec["modes"]:
            sub = root / f"{world}-{mode}"
            sub.mkdir(parents=True)
            (sub / K.REHEARSAL_MARK).write_text(
                f"rehearsal skip-canary-check {world} {mode}\n", encoding="utf-8"
            )
            sub_lines: list[str] = []
            _canary_phase(sub, world, env, sub_lines)
            if mode == "consolidate-only":
                G.consolidate(sub, env)
            for verb in ("size", "stage-main"):
                total += 1
                try:
                    if verb == "size":
                        G.fix_size(sub, env)
                    else:
                        st = ST.load(sub)
                        if (
                            st.get("n") is None
                        ):  # as if size had run: stage-main's own doors are read
                            ST.save(sub, ST.with_n(st, {lang: 30 for lang in LANGS}))
                        G.stage_main(sub, env)
                    lines.append(
                        f"skip-canary-check {world} {mode}: {verb} STAGED OR FIXED (NOT REFUSED)"
                    )
                except G.Stop as exc:
                    lines.append(
                        f"skip-canary-check {world} {mode}: {verb} STOP (not a refusal): {exc}"
                    )
                except K.Refused as exc:
                    ok = "the canary's state" in str(exc)
                    refused += ok
                    lines.append(f"skip-canary-check {world} {mode}: {verb} REFUSED: {exc}")
    return "REFUSED AT SIZE AND STAGE-MAIN" if refused == total else f"REFUSED {refused} OF {total}"


def run_case(root: Path, case: str, env: G.Env | None = None) -> tuple[str, list[str]]:
    """One case in an EMPTY (or absent) root. Returns (the word it read, its lines)."""
    if case not in CASES:
        raise K.Refused(f"rehearsal: no case {case!r} (one of {', '.join(CASES)})")
    root = Path(root)
    if root.exists() and any(root.iterdir()):
        raise K.Refused("rehearsal: the root is not empty (a rehearsal root is made once)")
    root.mkdir(parents=True, exist_ok=True)
    if case == "skip-canary-check":
        (root / K.REHEARSAL_MARK).write_text(
            "rehearsal skip-canary-check: four sub-roots, synthesized, never dispatched\n",
            encoding="utf-8",
        )
        lines0: list[str] = [G.REHEARSAL_NOTE]
        return _skip_canary_check(root, env if env is not None else G.Env(), lines0), lines0
    (root / K.REHEARSAL_MARK).write_text(
        f"rehearsal {case}: synthesized, never dispatched\n", encoding="utf-8"
    )
    env = env if env is not None else G.Env()
    lines: list[str] = []
    try:
        rd = _canary_phase(root, case, env, lines)
        _doc, cl = G.consolidate(root, env)
        lines += cl
        from m12kit import canary

        _c, kl, held = canary.check(root, env)
        lines += kl
        if held:
            holds = ST.load(root)["holds"]
            if ST.HOLD_UNREADABLE in holds:
                return "T_NN UNREADABLE STOP", lines
            return ("KNOWN-ANSWER STOP" if ST.HOLD_KNOWN_ANSWERS in holds else "HOLD"), lines
        lines += G.fix_size(root, env)
        sl, out = G.stage_main(root, env)
        lines += sl + G.stage_lines(out)
        rd.read(out)
        _settle(root, env, rd, lines)
        _doc, cl = G.consolidate(root, env)
        lines += cl
        from m12kit import headroom, score

        _m, s3, sc = score.score(root)
        lines += sc
        _h, hl = headroom.run(root)
        lines += hl
        return str(s3["word"]), lines
    except G.Stop as exc:
        msg = str(exc)
        lines.append(f"STOP: {msg}")
        if msg.startswith("G5 SPEND"):
            return "SPEND STOP", lines
        if msg.startswith("G7 SIZE"):
            return "OQ-M12", lines
        return "STOP", lines


def run(
    root: Path, cases: Sequence[str] | None = None, env: G.Env | None = None
) -> tuple[bool, list[str]]:
    """``rehearse --root R [--case C]``: each case in R/<case> (a fresh root); True when every case read its word. The
    xc3 names round's cases (m12kit.rehearse_xc3.XC3_CASES) run only when named."""
    from m12kit import rehearse_xc3

    names = list(cases) if cases else list(CASES)
    ok = True
    out: list[str] = []
    for name in names:
        if name in rehearse_xc3.XC3_CASES:
            word, lines = rehearse_xc3.run_case(Path(root) / name, name, env)
            want = rehearse_xc3.XC3_CASES[name]["expect"]
        else:
            word, lines = run_case(Path(root) / name, name, env)
            want = CASES[name]["expect"]
        good = word == want
        ok &= good
        st = ST.load(Path(root) / name)
        out.append(
            f"M12KIT REHEARSAL {name}: {word} (expected {want}) -> {'OK' if good else 'NOT OK'} | waves "
            f"{len(st['waves'])} shards {len(ST.shards(st))} | {G.REHEARSAL_NOTE}"
        )
        out += [f"  {ln}" for ln in lines]
    return ok, out
