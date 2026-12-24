"""THE DRY RUN: the kit's whole route on a synthetic world, with stub planes and a labeller that knows the truth.
No database, no model, no text of the store (REV.05: every code path executed before review; BG.16: the pass
criterion shown passing a known-better case and failing a known-worse one).

Three languages, three outcomes ON PURPOSE:
  ru   a clean world: every step PASSES; one step is given a labeller's false alarm so that its TOP-UP is read
  zh   the stub d3 links 5 in 100 HELD rows to a wrong key above the bar; the proposal and the pack judge are not
       fooled, so M2 and M4 PASS, M1 FAILS, and the language keeps the wider of the two that passed
  fa   the labeller misses 10 of the 40 planted different items of the first step: NO READING
The run ends with one line a language saying whether the outcome is the one built in, and exits 1 if not.

What it does NOT show: that a leg reaches the real plane (BG.15 is owed to the live run), the SQL of the extract
(its own test runs it on the lane's test database), anything about real names.
"""

from __future__ import annotations

import json
from pathlib import Path

from attrkey import legs as L
from attrkey import population as P
from attrkey import rule as R
from attrkey import sampler as D
from attrkey import schema as S
from attrkey import scorer, synth
from attrkey.cli import c2_counts, run_one_leg
from attrkey.table import TableError

SEED = "attrkey-dryrun"
FALSE_HIGH = {"ru": 0.0, "zh": 0.05, "fa": 0.0}
EXPECT = {
    "ru": "every step passes, one after a top-up",
    "zh": "a d3 step fails after steps that passed",
    "fa": "the first step gets no reading",
}


def _label(root: Path, world: synth.World, name: str, lang: str, **kw: int) -> None:
    text = (root / S.draw_path(name)).read_text(encoding="utf-8")
    synth.hand_back(root, name, synth.label_draw(world, text, lang, **kw))


def _tuning(root: Path, world: synth.World, lang: str) -> None:
    tune = {"planted_different": R.PLANTED_DIFFERENT_TUNE, "planted_same": 0}
    D.draw_fit(root, lang)
    _label(
        root,
        world,
        S.draw_name("fit", lang),
        lang,
        planted_different=0,
        planted_same=R.PLANTED_SAME_TUNE,
    )
    scorer.fit(root, lang)
    D.draw_check(root, lang)
    _label(root, world, S.draw_name("check", lang), lang, **tune)
    D.draw_guardcheck(root, lang)
    _label(root, world, S.draw_name("guardcheck", lang), lang, planted_different=0, planted_same=0)


def _confirm(root: Path, world: synth.World, lang: str) -> dict:
    """Walk the chain: make whatever draw the next step needs, label it, score again."""
    first = 1000
    alarm_spent = False
    for _ in range(4 * len(R.METHODS)):
        ch = scorer.chain(root, lang)
        if ch["state"] != R.PENDING:
            return ch
        st = ch["steps"][-1]
        stages = S.FIRST_READING if st["need"] == "first" else S.TOPUP_READING
        frozen = D.read_counts(root, f"frozen-{lang}") or {}
        planted_left = True
        for stage in stages:
            if stage not in frozen["step_draws"][st["method"]]:
                continue
            if st["need"] == "topup" and stage == "tail2" and not st["tail1"]:
                continue
            name = S.draw_name(stage, lang, st["method"])
            try:
                scorer.draw_step(root, lang, st["method"], stage)
            except scorer.ScoreRefused:
                continue  # the door: this draw is not (or no longer) what the step needs
            kw = {"planted_different": 0, "planted_same": 0, "first": first}
            if planted_left:
                # a first reading: 40 planted different and 10 planted same; a top-up: 40 different, none same
                same = R.PLANTED_SAME_STEP if st["need"] == "first" else 0
                kw.update(planted_different=R.PLANTED_DIFFERENT_STEP, planted_same=same)
                planted_left = False
                if lang == "fa":
                    kw["missed"] = 10
            if (
                lang == "ru"
                and not alarm_spent
                and stage == "tail1"
                and st["n_tail"] >= 2 * R.TAIL_N
            ):
                kw["false_alarms"], alarm_spent = 1, True
            _label(root, world, name, lang, **kw)
            first += 100
    raise RuntimeError("the dry run's chain did not end")


def _outcome(lang: str, ch: dict) -> bool:
    verdicts = [st["verdict"] for st in ch["steps"]]
    if lang == "ru":
        topped = any(st["tail2"] is not None and st["planted2"] for st in ch["steps"])
        return bool(verdicts) and set(verdicts) == {R.PASS} and ch["adopted"] is not None and topped
    if lang == "zh":
        return verdicts[-1] == R.FAIL and R.PASS in verdicts and ch["adopted"] in ch["passed"]
    return verdicts == [R.NO_READING] and ch["adopted"] is None


def run(root: Path, *, rows: int = 4000) -> int:
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        print(f"DRYRUN REFUSED: {root} is not empty (a dry run takes a new run root)")
        return L.EXIT_REFUSED
    print(f"# attrkey dry run: synthetic world, stub planes, {rows} rows a language; counts only")
    world = synth.make_world(SEED, rows_per_lang=rows, n_keys=2 * rows, false_high=FALSE_HIGH)
    cfg = P.RunConfig(
        seed=SEED, mass_min=0.9, gap=0.1, pack_confidence=0.9, cosine_floor=0.3, cosine_arm=0.8
    )
    P.write_config(root, cfg)
    P.write_extract(root, world.rows, world.keys)
    planes = synth.stub_planes(world)
    try:
        scorer.draw_step(root, "ru", "M1", "tail1")
        refused = False
    except (D.DrawRefused, scorer.ScoreRefused, TableError):
        refused = True
    print(f"DRYRUN-REFUSAL-STEP-DRAW-BEFORE-ANYTHING refused={'yes' if refused else 'no'}")
    ok = refused
    for lang in cfg.langs:
        for leg in ("propose", "shortlist", "d3"):
            out = run_one_leg(root, leg, lang, planes, width=synth.STUB_CAP, restart=False)
            print(
                f"DRYRUN-{lang}-LEG-{leg} answered={out.get('answered', out.get('rows'))} errored={out.get('errored', 0)}"
            )
    try:
        L.run_pack(root, "ru", planes, k=synth.STUB_CAP)
        refused = False
    except L.LegRefused:
        refused = True
    print(f"DRYRUN-REFUSAL-PACK-LEG-WITHOUT-ITS-CAP refused={'yes' if refused else 'no'}")
    ok = ok and refused
    P.set_pack_cap(root, dict.fromkeys(cfg.langs, rows))
    for lang in cfg.langs:
        out = run_one_leg(root, "pack", lang, planes, width=synth.STUB_CAP, restart=False)
        print(f"DRYRUN-{lang}-LEG-pack answered={out['answered']} errored={out['errored']}")
        table = L.assemble(root, lang)
        print(
            f"DRYRUN-{lang}-TABLE rows={table['rows']} keys={table['keys']} pairs={table['pairs']}"
        )
        c2 = c2_counts(root, lang)
        low = c2["at_lowest_grid"]
        print(
            f"DRYRUN-{lang}-C2 fit_pool={c2['fit_pool']} accepts_at_lowest_grid={json.dumps(low['accepts_total'], sort_keys=True)}"
        )
        _tuning(root, world, lang)
        frozen = scorer.freeze(root, lang)
        # a draw is made once: asking again returns the same stamp
        late = D.draw_fit(root, lang)["n"] == R.FIT_PAIRS
        print(
            f"DRYRUN-{lang}-FROZEN order={','.join(frozen['order']) or 'none'} fit_draw_unchanged={'yes' if late else 'no'}"
        )
        ch = _confirm(root, world, lang)
        result = scorer.score(root, lang)
        for line in scorer.lines(result):
            print(line)
        again = (root / "counts" / f"score-{lang}.json").read_bytes()
        scorer.score(root, lang)
        same = again == (root / "counts" / f"score-{lang}.json").read_bytes()
        good = _outcome(lang, ch)
        ok = ok and good and same
        print(
            f"DRYRUN-{lang}-EXPECTED built_in={EXPECT[lang]!r} seen={'yes' if good else 'no'} rescore_same_bytes={'yes' if same else 'no'}"
        )
    print(
        f"DRYRUN-RESULT ok={'yes' if ok else 'no'} model_calls=0 stub_calls={json.dumps(dict(sorted(world.calls.items())))}"
    )
    return 0 if ok else 1
