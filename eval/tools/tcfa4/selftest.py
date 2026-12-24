"""The zero-cost card evidence of TC-FA-4 (C1, C2, C3, C4 determinism, STAGING). No model, no database, no network.

``python -m tcfa4.selftest --work DIR`` (PYTHONPATH=src:eval/tools) prints keyed lines; DIR receives the rehearsal's
throwaway files (never tracked). Every prediction file here is SYNTHESIZED (R-139-13); the scorer and the verdict
rule are the real ones. The fa leg uses the structure-only stand-in of the real pack (``sim.fa_standin_units``): the
real pack is not read before the PREREG tag (EVAL.14); its own audit runs at the sitting (``cli audit``).
Deterministic: two runs print byte-identical output (the RERUN evidence compares them).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import numpy as np

from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import GoldClaim
from tcfa4 import legs as legs_mod
from tcfa4.score import Tally, tally
from tcfa4.sim import LegParams, _runs, fa_standin_units
from tcfa4.verdict import LegRuns, decide

#: The latent parameters of the synthesized CONTROL (p01_frozen_replicates.out; fa assumed).
PARAMS = {
    "en": LegParams(p=112 / 215, q=0.866, s=133 / 215, d=0.04),
    "ru": LegParams(p=107 / 171, q=0.832, s=73 / 171, d=0.04),
    "zh": LegParams(p=40 / 84, q=0.925, s=48 / 84, d=0.04),
    "fa": LegParams(p=0.55, q=0.95, s=0.40, d=0.04),
}


def _units() -> dict[str, tuple[legs_mod.Unit, ...]]:
    suite, _ = legs_mod.load_suite_legs(Path(legs_mod.SUITE_GOLD_ROOT))
    out = dict(suite)
    out["fa"] = fa_standin_units()
    return out


def _echo(unit: legs_mod.Unit) -> ExtractionPrediction:
    """Gold-echo: every gold claim exactly (suite); a claim on every fa anchor with the fact's polarity."""
    if unit.leg != "fa":
        return ExtractionPrediction(entities=[], relations=[], claims=list(unit.passage.claims))
    from tcfa4.sim import _fa_claim

    claims = [
        _fa_claim(f.anchor_start, f.anchor_end, "negates" if f.polarity == "negates" else "affirms")
        for f in unit.facts
    ]
    return ExtractionPrediction(entities=[], relations=[], claims=claims)


def _control(
    units: dict[str, tuple[legs_mod.Unit, ...]], seed: int
) -> dict[str, tuple[list[Tally], list[Tally]]]:
    rng = np.random.default_rng(seed)
    out = {}
    for leg in legs_mod.GATED_LEGS:
        ctl, _ = _runs(units[leg], PARAMS[leg], rng, x_found=0.0, x_correct=0.0)
        out[leg] = (ctl[0], ctl[1])
    return out


def _drop(ts: list[Tally], share: float, seed: int) -> list[Tally]:
    """Known-bad: a share of each item's MATCHED gold claims removed from the prediction (planted failure)."""
    rng = np.random.default_rng(seed)
    out = []
    for t in ts:
        keep = frozenset(i for i in sorted(t.matched_gold) if rng.random() >= share)
        lost = len(t.matched_gold) - len(keep)
        ok = max(0, t.second_ok - lost)
        out.append(Tally(t.item_id, len(keep), t.n_gold, t.n_pred - lost, min(ok, len(keep)), keep))
    return out


def _verdict_line(res: dict[str, Any]) -> str:
    return " ".join(f"{leg}={v['verdict']}" for leg, v in res["legs"].items())


def section_c2(units: dict[str, tuple[legs_mod.Unit, ...]]) -> None:
    ls = legs_mod.LegSet(units=units, sources={})
    res = legs_mod.audit(ls)
    for leg, row in res["legs"].items():
        print(
            f"C2 COUNTS {leg}: items={row['items']} gold={row['gold']} items_without_gold={row['items_without_gold']}"
        )
    print(
        f"C2 ITEM AUDIT suite legs: loader checks (content hash, spans, recounts) passed, problems={len(res['problems'])}"
    )


def section_c1(units: dict[str, tuple[legs_mod.Unit, ...]]) -> None:
    ctl = _control(units, seed=11)
    trt = _control(units, seed=12)
    base = {leg: LegRuns(leg, ctl[leg], trt[leg], len(units[leg])) for leg in legs_mod.GATED_LEGS}
    a = decide(base, name="c1")
    rev = {
        leg: LegRuns(
            leg,
            (ctl[leg][0][::-1], ctl[leg][1][::-1]),
            (trt[leg][0][::-1], trt[leg][1][::-1]),
            len(units[leg]),
        )
        for leg in legs_mod.GATED_LEGS
    }
    b = decide(rev, name="c1")
    same = json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    print(
        f"C1 items in reverse order: whole verdict JSON byte-identical={int(same)} ({a['verdict']})"
    )
    # claim order and whitespace codepoints inside a prediction (the C1 whitespace audit)
    unit = next(
        u
        for u in units["en"]
        if len(u.passage.claims) >= 2 and any(" " in c.value_raw for c in u.passage.claims)
    )
    pred = _echo(unit)
    t0 = tally(unit, pred)
    t_rev = tally(unit, ExtractionPrediction(entities=[], relations=[], claims=pred.claims[::-1]))
    print(f"C1 claims in reverse order: tally equal={int(t0 == t_rev)}")
    for name, cp in (
        ("nbsp", " "),
        ("narrow_nbsp", " "),
        ("thin_space", " "),
        ("double_space", "  "),
    ):
        claims = [
            GoldClaim.model_validate(
                {
                    **c.model_dump(),
                    "value_raw": c.value_raw.replace(" ", cp),
                    "entity_surface": c.entity_surface.replace(" ", cp),
                }
            )
            for c in pred.claims
        ]
        tv = tally(unit, ExtractionPrediction(entities=[], relations=[], claims=claims))
        print(f"C1 whitespace variant {name}: tally equal to the original={int(tv == t0)}")
    zw = [
        GoldClaim.model_validate({**c.model_dump(), "value_raw": c.value_raw.replace(" ", "‌")})
        for c in pred.claims
    ]
    tz = tally(unit, ExtractionPrediction(entities=[], relations=[], claims=zw))
    print(
        f"C1 ZWNJ is not whitespace (a Persian half-space is a letter-level difference): tally equal={int(tz == t0)} (expected 0)"
    )
    fa_u = next(u for u in units["fa"] if len(u.facts) >= 3)
    fp = _echo(fa_u)
    print(
        "C1 fa claims in reverse order: tally equal="
        f"{int(tally(fa_u, fp) == tally(fa_u, ExtractionPrediction(entities=[], relations=[], claims=fp.claims[::-1])))}"
    )


def section_c3(units: dict[str, tuple[legs_mod.Unit, ...]]) -> None:
    ctl = _control(units, seed=21)
    good: dict[str, LegRuns] = {}
    for leg in legs_mod.GATED_LEGS:
        echo = [tally(u, _echo(u)) for u in units[leg]]
        good[leg] = LegRuns(leg, ctl[leg], (echo, echo), len(units[leg]))
    g = decide(good, name="c3good")
    print(
        f"C3 KNOWN-GOOD B = gold-echo predictions on every leg, A synthesized at p01's levels: whole rule {g['verdict']} ({_verdict_line(g)})"
    )
    bad: dict[str, LegRuns] = {}
    for leg in legs_mod.GATED_LEGS:
        a1, a2 = ctl[leg]
        if leg in ("en", "fa"):
            share = 0.40 if leg == "en" else 0.30
            b = (_drop(a1, share, 31), _drop(a2, share, 32))
        else:
            b = (a1, a2)
        bad[leg] = LegRuns(leg, (a1, a2), b, len(units[leg]))
    k = decide(bad, name="c3bad")
    print(
        "C3 KNOWN-BAD B = A's synthesized predictions with planted failures (40% of en matched claims dropped; 30% of fa "
        f"covered facts lost, as when Persian quotes are normalised and no longer ground): whole rule {k['verdict']} "
        f"(en={k['legs']['en']['verdict']} fa={k['legs']['fa']['verdict']})"
    )
    # Fable review rows: the fa negation and nothing cases, and a modality known-bad (m5); each is the whole rule over
    # synthesized runs (the control at the p01 / fa levels; the treatment built from the SAME latent by tcfa4.sim._runs)
    for label, leg, kw in (
        ("C3 KNOWN-BAD fa: B = A with every negated fact affirmed", "fa", {"mode": 2}),
        ("C3 KNOWN-BAD fa: B extracts nothing on fa", "fa", {"mode": 3}),
        (
            "C3 KNOWN-BAD en modality: 40% of B's correct modalities turned wrong",
            "en",
            {"x_correct": 0.40},
        ),
    ):
        rng = np.random.default_rng(77)
        lrs: dict[str, LegRuns] = {}
        for g_leg in legs_mod.GATED_LEGS:
            if g_leg == leg:
                c, t = _runs(
                    units[g_leg],
                    PARAMS[g_leg],
                    rng,
                    x_found=0.0,
                    x_correct=kw.get("x_correct", 0.0),
                    mode=kw.get("mode"),
                )
            else:
                c, t = _runs(units[g_leg], PARAMS[g_leg], rng, x_found=0.0, x_correct=0.0)
                t = c
            lrs[g_leg] = LegRuns(g_leg, (c[0], c[1]), (t[0], t[1]), len(units[g_leg]))
        r = decide(lrs, name=f"c3/{leg}/{kw}")
        print(f"{label}: whole rule {r['verdict']} ({leg}={r['legs'][leg]['verdict']})")


def section_c4_determinism(units: dict[str, tuple[legs_mod.Unit, ...]]) -> None:
    ctl = _control(units, seed=41)
    trt = _control(units, seed=42)
    lr = {leg: LegRuns(leg, ctl[leg], trt[leg], len(units[leg])) for leg in legs_mod.GATED_LEGS}
    x = json.dumps(decide(lr, name="det"), sort_keys=True).encode()
    y = json.dumps(decide(lr, name="det"), sort_keys=True).encode()
    print(
        f"C4 DETERMINISM the same tallies scored twice: verdict JSON byte-identical={int(x == y)} sha256={hashlib.sha256(x).hexdigest()[:16]}"
    )


def section_attribution(work: Path) -> None:
    from km.common.config import load_config
    from tcfa4.arms import Arm
    from tcfa4.drive import RunSpec, run_arm
    from tcfa4.stub import StubLLM, stub_identity

    cfg = load_config()
    us = {"en": tuple(_units()["en"][:3]), "ru": tuple(_units()["ru"][:3])}
    ls = legs_mod.LegSet(units=us, sources={})
    arm = Arm("A", Path("prompts/extractor/v1.md"), Path("km.toml"), ("en", "ru", "zh"), "unused")
    # two extract aliases: reads 1-2 en start, 3-4 en end, 5-6 ru start; from read 7 (ru end) the root moves
    res = run_arm(
        ls,
        arm,
        1,
        cfg.toml,
        StubLLM,
        stub_identity("root", change_after=6),
        # the candidate's extract call states enable_thinking false (H-VERSION 7decc782e, OI-798; D-117)
        RunSpec("root", "false", 100),
        plan_phase="ingestion",
    )
    print(
        f"ATTRIBUTION identity moved inside leg ru: en voids={len(res.legs['en']['voids'])} ru voids={len(res.legs['ru']['voids'])} ru void names identity={int(any('identity moved' in v for v in res.legs['ru']['voids']))}"
    )
    lr = {
        "en": LegRuns("en", ([], []), ([], []), 3, voids=res.legs["en"]["voids"]),
        "ru": LegRuns("ru", ([], []), ([], []), 3, voids=res.legs["ru"]["voids"]),
    }
    out = decide(lr, name="attr")
    print(
        f"ATTRIBUTION the voided leg reads {out['legs']['ru']['verdict']}, never a low score; its reason is recorded={int(bool(out['legs']['ru']['reasons']))}"
    )


def section_rehearsal(work: Path) -> None:
    """STAGING: the CLI end to end on the stub adapter: arms-check, run A1 A2 B1 B2, score."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    repo_toml = Path("km.toml").resolve()
    text = repo_toml.read_text(encoding="utf-8")
    repo_fc = tomllib.loads(text)["languages"]["first_class"]
    a_toml = work / "arm-A" / "km.toml"
    b_toml = work / "arm-B" / "km.toml"
    a_toml.parent.mkdir()
    b_toml.parent.mkdir()
    old = f"first_class = {json.dumps(repo_fc)}"
    if old not in text:
        raise SystemExit(f"rehearsal: cannot find the first_class line ({old})")
    # arm A is the configuration WITHOUT the Farsi change: on the candidate tree km.toml already carries fa
    # (H-VERSION 7decc782e, D-117), so A drops it there; B is A plus fa (else A and B render one prompt)
    fc = [lang for lang in repo_fc if lang != "fa"]
    a_toml.write_text(text.replace(old, f"first_class = {json.dumps(fc)}", 1), encoding="utf-8")
    b_toml.write_text(
        text.replace(old, f"first_class = {json.dumps(sorted(set(fc) | {'fa'}))}", 1),
        encoding="utf-8",
    )
    from tcfa4.arms import Arm, render_arm

    arms_doc: dict[str, Any] = {"arms": {}}
    for name, tp, f in (("A", a_toml, fc), ("B", b_toml, sorted(set(fc) | {"fa"}))):
        arm = Arm(name, Path("prompts/extractor/v1.md").resolve(), tp, tuple(sorted(f)), "")
        _, sha = render_arm(arm)
        arms_doc["arms"][name] = {
            "prompt": str(arm.prompt),
            "toml": str(tp),
            "first_class": f,
            "rendered_sha256": sha,
            "toml_sha256": hashlib.sha256(tp.read_bytes()).hexdigest(),
        }
    arms_file = work / "arms.json"
    arms_file.write_text(json.dumps(arms_doc), encoding="utf-8")
    # the synthetic stand-in fa pack (no real text)
    pack = work / "fa-standin.jsonl"
    rows = []
    for u in fa_standin_units()[:6]:
        rows.append(
            {
                "unit_id": u.item_id,
                "text": u.passage.text,
                "doc_id": "",
                "char_start": 0,
                "facts": [
                    {
                        "anchor_start": f.anchor_start,
                        "anchor_end": f.anchor_end,
                        "anchor": u.passage.text[f.anchor_start : f.anchor_end] + str(f.index),
                        "polarity": f.polarity,
                    }
                    for f in u.facts
                ],
            }
        )
    # make every anchor unique: give each fact's anchor its own digits in the text
    fixed = []
    for r in rows:
        t = list(r["text"])
        for f in r["facts"]:
            mark = f"f{f['anchor_start']:06d}x"
            t[f["anchor_start"] : f["anchor_end"]] = list(mark)
            f["anchor"] = mark
        r["text"] = "".join(t)
        fixed.append(r)
    pack.write_text("\n".join(json.dumps(r) for r in fixed) + "\n", encoding="utf-8")
    sha = hashlib.sha256(pack.read_bytes()).hexdigest()
    env = {**os.environ, "PYTHONPATH": os.environ.get("PYTHONPATH", "src:eval/tools")}
    env.pop("KM_DISPATCH_URL", None)
    py = sys.executable

    def cli(*argv: str, toml: Path | None = None) -> tuple[int, str]:
        e = dict(env)
        if toml is not None:
            e["KM_TOML"] = str(toml)
        p = subprocess.run([py, "-m", "tcfa4.cli", *argv], capture_output=True, text=True, env=e)
        lines = [
            ln
            for ln in (p.stdout + p.stderr).splitlines()
            if ln.startswith(("ARMS-CHECK", "RUN ", "VERDICT", "REFUSED", "AUDIT problems"))
        ]
        return p.returncode, " | ".join(lines)

    rc, out = cli("arms-check", "--arms", str(arms_file))
    print(f"ZERO-COST arms-check rc={rc} {out}")
    common = ["--fa-pack", str(pack), "--expect-fa-sha256", sha]
    rc, out = cli("audit", *common)
    print(
        f"ZERO-COST audit refuses the 6-unit stand-in pack against the card's 96/561: rc={rc} {out.split(' [')[0]}"
    )
    rcs = []
    for arm, tp in (("A", a_toml), ("B", b_toml)):
        for run in ("1", "2"):
            rc, out = cli(
                "run",
                "--arms",
                str(arms_file),
                "--arm",
                arm,
                "--run",
                run,
                "--out",
                str(work / "runs"),
                "--expect-root",
                "stub-root",
                "--expect-thinking",
                "false",
                "--adapter",
                "stub",
                *common,
                toml=tp,
            )
            rcs.append(rc)
            print(f"ZERO-COST run {arm}{run} rc={rc} {out.split(' width=')[0]}")
    rc, out = cli(
        "run",
        "--arms",
        str(arms_file),
        "--arm",
        "B",
        "--run",
        "1",
        "--out",
        str(work / "runs-wrong"),
        "--expect-root",
        "stub-root",
        "--expect-thinking",
        "false",
        "--adapter",
        "stub",
        *common,
        toml=a_toml,
    )
    print(
        f"ZERO-COST refusal: arm B run under arm A's km.toml rc={rc} refused={int('REFUSED' in out)}"
    )
    rc, out = cli(
        "run",
        "--arms",
        str(arms_file),
        "--arm",
        "A",
        "--run",
        "1",
        "--out",
        str(work / "runs-live"),
        "--expect-root",
        "stub-root",
        "--expect-thinking",
        "false",
        "--adapter",
        "live",
        *common,
        toml=a_toml,
    )
    print(f"ZERO-COST refusal: --adapter live without --go rc={rc} refused={int('REFUSED' in out)}")
    rc, out = cli(
        "score",
        "--runs-root",
        str(work / "runs"),
        "--card",
        "ab",
        "--out",
        str(work / "verdict.json"),
        "--arms",
        str(arms_file),
        *common,
    )
    print(
        f"ZERO-COST score rc={rc} {out.split('(')[0].strip()} marked-not-a-reading={int('NOT A READING' in out)}"
    )
    ok = all(r == 0 for r in rcs) and rc == 0
    print(
        f"ZERO-COST REHEARSAL every leg end to end on the stub adapter (no network, no model): {'PASS' if ok else 'FAIL'}"
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    args = ap.parse_args()
    units = _units()
    section_c2(units)
    section_c1(units)
    section_c3(units)
    section_c4_determinism(units)
    section_attribution(Path(args.work))
    section_rehearsal(Path(args.work) / "rehearsal")
    print("SELF-TEST END")
    return 0


if __name__ == "__main__":
    sys.exit(main())
