"""THE SCORER: from label files to the fit, the gross check, the chain's order, every step's verdict and a
language's result (plan B1 to B3, S4). No model, no database, no clock: two runs give the same bytes.

WHAT IT READS. Label files handed back by the label kit (:mod:`attrkey.schema`), each bound to its draw by the
draw file's sha256 and refused when it does not cover the draw exactly. Nothing else of the kit's.

THE ORDER OF ACTS, each refusing until the one before it is on disk:
  :func:`fit`      FIT labels -> the language's one d3 threshold: the lowest grid value with no counted pair among
                   the FIT accepts at or above it; the operating point is that value plus the margin. No threshold
                   (and so no d3 method in the chain) when a counted pair sits above the whole grid, or when fewer
                   than the 80 FIT pairs were labelled; never below the lowest score band a labelled pair is in
  :func:`check`    CHECK labels -> a method with 2 or more counted pairs among its first 40 CHECK accepts is out
  :func:`freeze`   the accept lists at the operating point and the chain's order, fixed (the content of tag 1)
  :func:`step`     one method's verdict by :func:`attrkey.rule.step_verdict` (the rule's only implementation)
  :func:`chain`    the steps in the frozen order, stopping at the first FAIL or NO READING
  :func:`draw_step` the door for a step's draw: only what the chain is waiting for
  :func:`score`    all of it as one committed counts file and one line a fact

COUNTED = final "different", or still undecided after the panel (:func:`attrkey.schema.counted`). Nothing is
dropped or replaced.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from attrkey import methods as M
from attrkey import population as P
from attrkey import rule as R
from attrkey import sampler as D
from attrkey import schema as S
from attrkey.guards import ROW_LOCAL_GUARDS
from attrkey.legs import write_counts
from attrkey.table import Pair, Table, load


class ScoreRefused(RuntimeError):
    """The scorer may not read this yet, or the label file is not the draw's."""


# ------------------------------------------------------------------------------------------------ label files
def read_labels(root: Path, name: str) -> tuple[dict[str, dict], list[dict]] | None:
    """(real pair id -> label line, planted lines) of one draw, or None when no label file is there yet.
    Refused when the file is not this draw's, does not cover it exactly, or its stamp does not match."""
    path = root / S.label_path(name)
    if not path.is_file():
        return None
    draw_file = root / S.draw_path(name)
    if not draw_file.is_file():
        raise ScoreRefused(f"{name}: a label file with no draw")
    draw_text, text = draw_file.read_text(encoding="utf-8"), path.read_text(encoding="utf-8")
    try:
        want = S.label_stamp(name, S.sha256_text(draw_text), text)
        S.check_labels_cover_draw(draw_text, text)
    except S.SchemaError as exc:
        raise ScoreRefused(f"{name}: {exc}") from exc
    stamp = D.read_counts(root, f"labels-{name}")
    if stamp is None or any(stamp.get(k) != v for k, v in want.items()):
        raise ScoreRefused(
            f"{name}: the label stamp is missing or is not the stamp of this label file and draw"
        )
    lines = [json.loads(ln) for ln in S.split_lines(text)]
    return {r["pair_id"]: r for r in lines if r["planted"] is None}, [
        r for r in lines if r["planted"] is not None
    ]


def planted_reading(planted: Sequence[Mapping[str, Any]]) -> R.Planted:
    diff = [r for r in planted if r["planted"] == S.PLANTED_DIFFERENT]
    same = [r for r in planted if r["planted"] == S.PLANTED_SAME]
    return len(diff), sum(map(S.counted, diff)), len(same), sum(map(S.counted, same))


def draw_names(root: Path, lang: str) -> list[str]:
    """The draws of a language that exist, by their stamps."""
    out = []
    for path in sorted((root / "counts").glob("draw-*.json")):
        stamp = json.loads(path.read_text(encoding="utf-8"))
        if stamp["lang"] == lang:
            out.append(stamp["draw"])
    return out


def all_labels(root: Path, lang: str) -> dict[str, dict]:
    """Every real pair of the language that has a label, from every label file. A pair has ONE label: a draw
    never re-issues a labelled pair, and a second label for one pair is refused here."""
    out: dict[str, dict] = {}
    for name in draw_names(root, lang):
        got = read_labels(root, name)
        for pid, rec in (got[0] if got else {}).items():
            if pid in out:
                raise ScoreRefused(f"{name}: a pair is labelled in two label files")
            out[pid] = rec
    return out


# ------------------------------------------------------------------------------------------------ the fit
def fit(root: Path, lang: str) -> dict[str, Any]:
    """Score the FIT labels and write ``counts/fit-<lang>.json``. Refused once the language is frozen."""
    if (
        D.read_counts(root, f"frozen-{lang}") is not None
        and D.read_counts(root, f"fit-{lang}") is not None
    ):
        return D.fit_result(root, lang)
    name = S.draw_name("fit", lang)
    got = read_labels(root, name)
    if got is None:
        raise ScoreRefused(f"{lang}: the FIT draw has no label file yet")
    real, planted = got
    table = load(root, lang)
    sig = table.signal()
    scores = {
        m["pair_id"]: sig[(m["row_id"], m["key_id"])]["context"]["p"] for m in D.members(root, name)
    }
    counted_scores = sorted(scores[pid] for pid, rec in real.items() if S.counted(rec))
    worst = counted_scores[-1] if counted_scores else None
    # Two refusals the plan does not spell out, both on the split side: a fit on fewer than its 80 pairs is no
    # fit, and the threshold is never placed below the lowest score band that holds a labelled pair (no label
    # says anything about pairs down there).
    lowest_read = min(
        (lo for lo, hi in R.FIT_BANDS if any(lo <= scores[p] < hi for p in real)), default=None
    )
    enough = len(real) >= R.FIT_PAIRS and lowest_read is not None
    grid = None
    if enough:
        grid = next(
            (g for g in R.GRID if g >= lowest_read - 1e-9 and (worst is None or g > worst)), None
        )
    bands = {
        f"{lo:.1f}": {
            "pairs": sum(lo <= scores[p] < hi for p in real),
            "counted": sum(lo <= scores[p] < hi and S.counted(real[p]) for p in real),
        }
        for lo, hi in R.FIT_BANDS
    }
    n_planted, caught, _, same_counted = planted_reading(planted)
    out = {
        "lang": lang,
        "pairs": len(real),
        "counted": len(counted_scores),
        "highest_counted_score": worst,
        "threshold": grid,
        "operating": None if grid is None else round(grid + R.MARGIN, 2),
        "enough_pairs": enough,
        "lowest_band_read": lowest_read,
        "bands": bands,
        "planted_different": n_planted,
        "planted_different_caught": caught,
        "planted_same_counted": same_counted,
        "undecided": sum(rec["final"] == S.FINAL_UNDECIDED for rec in real.values()),
    }
    write_counts(root, f"fit-{lang}", out)
    return out


# ------------------------------------------------------------------------------------------------ the check
def _counted_of(labels: Mapping[str, dict], seed: str, pairs: Sequence[Pair], what: str) -> int:
    n = 0
    for p in pairs:
        pid = S.pair_id(seed, *p)
        if pid not in labels:
            raise ScoreRefused(f"{what}: a pair of the sample has no label yet")
        n += S.counted(labels[pid])
    return n


def check(root: Path, lang: str) -> dict[str, Any]:
    """The gross check on CHECK rows, the guard check's reading and the noise switch (plan S4.2, B2, B5)."""
    cfg = P.load_config(root)
    table, rep = D.operating_replay(root, lang)
    labels = all_labels(root, lang)
    per = D.check_sample(table, rep, cfg.seed)
    methods: dict[str, Any] = {}
    for m, pairs in per.items():
        counted = _counted_of(labels, cfg.seed, pairs, f"{lang} CHECK {m}")
        methods[m] = {"read": len(pairs), "counted": counted, "out": counted >= R.GROSS_CHECK_DROP}
    tuning = [read_labels(root, S.draw_name(stage, lang)) for stage in S.TUNING_STAGES]
    if tuning[1] is None:
        raise ScoreRefused(f"{lang}: the CHECK draw has no label file yet")
    undecided = sum(
        rec["final"] == S.FINAL_UNDECIDED for got in tuning if got for rec in got[0].values()
    )
    planted = [planted_reading(got[1]) for got in tuning if got]
    events = undecided + sum(p[3] for p in planted)
    guard = _guardcheck(root, lang, rep, labels) if tuning[2] is not None else None
    return {
        "methods": methods,
        "noise_events": events,
        "noise_switch": events >= R.NOISE_SWITCH_EVENTS,
        "planted_different": sum(p[0] for p in planted),
        "planted_different_caught": sum(p[1] for p in planted),
        "guardcheck": guard,
    }


def _guardcheck(root: Path, lang: str, rep: M.Replay, labels: Mapping[str, dict]) -> dict[str, Any]:
    """Of the guard-check pairs the labellers call the same: which guard threw each away (report-only). A pair's
    label may sit in another draw's file (a pair is issued once), so every label of the language is read."""
    blocked: dict[Pair, set[str]] = {}
    for m in M.MODEL_METHODS:
        for p, guards in (*rep.vetoes[m].items(), *rep.holds[m].items()):
            blocked.setdefault(p, set()).update(guards)
    same_by_guard = dict.fromkeys((*ROW_LOCAL_GUARDS, "G5", "G8"), 0)
    n_same = n_read = 0
    for mem in D.members(root, S.draw_name("guardcheck", lang)):
        rec = labels.get(mem["pair_id"])
        if rec is None:
            continue
        n_read += 1
        if S.counted(rec):
            continue
        n_same += 1
        for g in sorted(blocked.get((mem["row_id"], mem["key_id"]), ())):
            same_by_guard[g] += 1
    return {"read": n_read, "same": n_same, "same_by_guard": same_by_guard}


# ------------------------------------------------------------------------------------------------ the order
def chain_order(
    held_tail: Mapping[str, int],
    check_counted: Mapping[str, int | None],
    yields: Mapping[str, float],
    fitted: bool,
) -> dict[str, Any]:
    """The chain of one language (plan S4.2, S4.3), from label-free counts and CHECK labels only.

    OUT: a method the gross check dropped; a d3 method when the fit found no threshold; a method with fewer than
    332 HELD tail accepts. ORDER among the rest: a subset before its superset; then fewer counted CHECK pairs,
    then the smaller yield share, then the name. SKIPPED: a method whose yield share is not above the largest
    yield share before it in the order (it would add nothing).
    """
    out_why: dict[str, str] = {}
    for m in R.METHODS:
        counted = check_counted[m]
        if m in R.USES_D3 and not fitted:
            out_why[m] = "no d3 threshold could be fitted"
        elif held_tail[m] < R.SHORT_TAIL_MIN:
            out_why[m] = f"fewer than {R.SHORT_TAIL_MIN} HELD tail accepts"
        elif counted is not None and counted >= R.GROSS_CHECK_DROP:
            out_why[m] = f"{counted} counted among its CHECK accepts"
    left = [m for m in R.METHODS if m not in out_why]
    order: list[str] = []
    while left:
        free = [m for m in left if not any(sub in left for sub in _subsets_of(m))]
        nxt = min(free, key=lambda m: (check_counted[m] or 0, yields[m], m))
        order.append(nxt)
        left.remove(nxt)
    kept, skipped, best = [], {}, -1.0
    for m in order:
        if yields[m] <= best:
            skipped[m] = "its yield share is not above a method before it"
        else:
            kept.append(m)
            best = yields[m]
    return {"order": kept, "skipped": skipped, "out": out_why}


def _subsets_of(method: str) -> list[str]:
    """The methods that lie inside ``method`` (they come before it)."""
    return [sub for sub, supers in R.SUBSET_OF.items() if method in supers]


# ------------------------------------------------------------------------------------------------ the freeze
def freeze(root: Path, lang: str) -> dict[str, Any]:
    """Fix the accept lists and the chain's order (what PREREG tag 1 pins). Made once: a second call returns the
    same stamp, and refuses when the table, the fit or the labels behind it have moved."""
    cfg = P.load_config(root)
    table, rep = D.operating_replay(root, lang)
    result = D.fit_result(root, lang)
    chk = check(root, lang)
    texts = {m: D.accept_text(table, cfg.seed, rep.accepts[m]) for m in R.METHODS}
    blocks = {m: D.step_blocks(table, cfg.seed, rep.accepts[m]) for m in R.METHODS}
    held_tail = {m: len(D.held(table, cfg.seed, rep.accepts[m], S.STRATUM_TAIL)) for m in R.METHODS}
    held_head = {m: len(D.held(table, cfg.seed, rep.accepts[m], S.STRATUM_HEAD)) for m in R.METHODS}
    yields = {m: round(M.yield_share(table, rep, m), 6) for m in R.METHODS}
    order = chain_order(
        held_tail,
        {m: chk["methods"][m]["counted"] for m in R.METHODS},
        yields,
        result["operating"] is not None,
    )
    body: dict[str, Any] = {
        "schema": S.SCHEMA_VERSION,
        "lang": lang,
        "config_sha256": cfg.sha256(),
        "table": (D.read_counts(root, f"table-{lang}") or {}).get("files_sha256"),
        "threshold": result["threshold"],
        "operating": result["operating"],
        "check": chk,
        "accepts_sha256": {m: S.sha256_text(t) for m, t in texts.items()},
        "accepts": {m: M.by_cell(table, rep.accepts[m]) for m in R.METHODS},
        "held_tail": held_tail,
        "held_head": held_head,
        "step_draws": {
            m: {stage: len(v) for stage, v in blocks[m].items() if v} for m in R.METHODS
        },
        "yield_share": yields,
        **order,
    }
    body = json.loads(
        json.dumps(body)
    )  # the form it has on disk, so a second freeze compares like with like
    body["sha256"] = S.sha256_text(json.dumps(body, ensure_ascii=False, sort_keys=True))
    before = D.read_counts(root, f"frozen-{lang}")
    if before is not None:
        if before != body:
            raise ScoreRefused(
                f"{lang}: already frozen, and the table, the fit or the labels no longer give that freeze"
            )
        return before
    for m, text in texts.items():
        path = D.accepts_path(root, lang, m)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    write_counts(root, f"frozen-{lang}", body)
    return body


# ------------------------------------------------------------------------------------------------ a step
def step(
    root: Path,
    lang: str,
    method: str,
    *,
    read: tuple[Table, M.Replay, dict[str, dict]] | None = None,
) -> dict[str, Any]:
    """One method's step: its counts and :func:`attrkey.rule.step_verdict`'s verdict. ``read``: the frozen table,
    its replay and the language's labels when the caller has them already (a chain reads them once)."""
    cfg = P.load_config(root)
    table, rep, labels = (
        read if read is not None else (*D.frozen_replay(root, lang)[:2], all_labels(root, lang))
    )
    blocks = D.step_blocks(table, cfg.seed, rep.accepts[method])
    n_tail = len(D.held(table, cfg.seed, rep.accepts[method], S.STRATUM_TAIL))
    n_head = len(D.held(table, cfg.seed, rep.accepts[method], S.STRATUM_HEAD))

    def counted(stages: Sequence[str]) -> int | None:
        pairs = [p for s in stages for p in blocks[s]]
        if any(S.pair_id(cfg.seed, *p) not in labels for p in pairs):
            return None
        return _counted_of(labels, cfg.seed, pairs, f"{lang} {method}")

    def planted(stages: Sequence[str]) -> R.Planted | None:
        """The planted items of one reading, pooled over the label files its draws have (None = none yet)."""
        files = [read_labels(root, S.draw_name(st, lang, method)) for st in stages if blocks[st]]
        found = [f for f in files if f is not None]
        return planted_reading([r for f in found for r in f[1]]) if found else None

    tail1 = counted(("tail1", "short_tail"))
    head1 = counted(("head",)) if blocks["head"] else None
    tail2 = counted(("tail2",)) if blocks["tail2"] else None
    head2 = counted(("head2",)) if blocks["head2"] else None
    planted1, planted2 = planted(S.FIRST_READING), planted(S.TOPUP_READING)
    verdict = R.step_verdict(
        n_tail=n_tail,
        n_head=n_head,
        tail1=tail1,
        head1=head1,
        planted1=planted1,
        tail2=tail2 if planted2 is not None else None,
        head2=head2 if planted2 is not None else None,
        planted2=planted2,
    )
    return {
        "method": method,
        "n_tail": n_tail,
        "n_head": n_head,
        "tail1": tail1,
        "tail2": tail2,
        "head1": head1,
        "head2": head2,
        "planted1": list(planted1) if planted1 else None,
        "planted2": list(planted2) if planted2 else None,
        "head_claim_allow": R.head_claim_allow(n_head)
        if R.SHORT_TAIL_MIN <= n_head < R.HEAD_TWO_STEP_MIN
        else None,
        **verdict,
    }


def chain(root: Path, lang: str) -> dict[str, Any]:
    """The steps in the frozen order. Stops at the first FAIL or NO READING, and waits at the first PENDING. The
    result is the passed method with the largest yield share; head rows only under that method's own claim."""
    frozen = D.read_counts(root, f"frozen-{lang}")
    if frozen is None:
        raise ScoreRefused(f"{lang}: the chain needs the freeze")
    steps: list[dict[str, Any]] = []
    stopped: str | None = None
    read = (*D.frozen_replay(root, lang)[:2], all_labels(root, lang)) if frozen["order"] else None
    for m in frozen["order"]:
        st = step(root, lang, m, read=read)
        steps.append(st)
        if st["verdict"] != R.PASS:
            stopped = st["verdict"]
            break
    passed = [st for st in steps if st["verdict"] == R.PASS]
    adopted = max(passed, key=lambda st: frozen["yield_share"][st["method"]], default=None)
    if not frozen["order"]:
        state = R.NO_READING
    elif stopped == R.PENDING:
        state = R.PENDING
    else:
        state = "DONE"
    return {
        "lang": lang,
        "order": frozen["order"],
        "steps": steps,
        "state": state,
        "stopped_by": stopped,
        "adopted": adopted["method"] if adopted and state == "DONE" else None,
        "adopted_head_claim": adopted["head_claim"] if adopted and state == "DONE" else None,
        "passed": [st["method"] for st in passed],
    }


def draw_step(root: Path, lang: str, method: str, stage: str) -> dict[str, Any]:
    """THE DOOR for a step's draw: the chain's stop rule, enforced where labels are bought (plan S4.5).

    Refused unless the chain is waiting for exactly this: ``method`` is the step the chain has reached, and
    ``stage`` belongs to the reading that step needs (its first reading; or the top-up its counts call for). So
    no draw is made for a method after a FAIL or a NO READING, none for a step that is not next, and no top-up
    that the first reading did not ask for.
    """
    ch = chain(root, lang)
    if ch["state"] != R.PENDING:
        why = ch["stopped_by"] or "every step is read"
        raise ScoreRefused(f"{lang}: the chain has ended ({why}); no further draw is made")
    st = ch["steps"][-1]
    if st["method"] != method:
        raise ScoreRefused(f"{lang}: the chain is at {st['method']}, not at {method}")
    if st["need"] == "first":
        allowed = set(S.FIRST_READING)
    else:
        allowed = set()
        if st["tail1"]:
            allowed.add("tail2")
        if st["head1"] and st["n_head"] >= R.HEAD_TWO_STEP_MIN:
            allowed.add("head2")
    if stage not in allowed:
        raise ScoreRefused(f"{lang} {method}: the step needs {sorted(allowed)}, not {stage}")
    return D.draw_step(root, lang, method, stage)


# ------------------------------------------------------------------------------------------------ report-only
def shared_scores(root: Path, lang: str, withheld: Sequence[str] = ()) -> dict[str, Any]:
    """Every method and arm scored on the labelled pairs it shares, and what the guards could have seen of every
    counted pair (plan S4.8, S1). Report-only: no verdict rests on it. ``withheld``: the chain's methods whose
    step has no verdict yet. Their HELD labels are NOT shown: how far the chain is bought is the owner's choice
    (plan S4.7), and a count of the next method's labelled pairs would be a look at its step before it is read."""
    cfg = P.load_config(root)
    table, rep = D.operating_replay(root, lang)
    labels = all_labels(root, lang)
    sig = table.signal()
    by_pid = {S.pair_id(cfg.seed, *p): p for p in sig}
    out: dict[str, Any] = {}
    for name, pairs in (*rep.accepts.items(), *rep.arms.items()):
        if name in withheld:
            out[name] = {"withheld": "its step has no verdict yet"}
            continue
        got = [labels[pid] for pid in (S.pair_id(cfg.seed, *p) for p in pairs) if pid in labels]
        out[name] = {"labelled": len(got), "counted": sum(map(S.counted, got))}
    counted_pairs = [by_pid[pid] for pid, rec in labels.items() if S.counted(rec) and pid in by_pid]
    seen = {
        g: sum(sig[p]["guards"][g] is not None for p in counted_pairs)
        for g in ROW_LOCAL_GUARDS
        if g != "G1"
    }
    signals = {
        s: sum(sig[p]["signals"][s] is not None for p in counted_pairs)
        for s in ("entity_types", "text_shape", "wordlist")
    }
    classes: dict[str, int] = {}
    for rec in labels.values():
        if rec["class"]:
            classes[rec["class"]] = classes.get(rec["class"], 0) + 1
    return {
        "methods": out,
        "labelled_pairs": len(labels),
        "counted_pairs": len(counted_pairs),
        "counted_pairs_a_guard_could_compare": seen,
        "counted_pairs_a_signal_could_compare": signals,
        "counted_by_class": dict(sorted(classes.items())),
    }


# ------------------------------------------------------------------------------------------------ the score
def score(root: Path, lang: str) -> dict[str, Any]:
    """Everything the scorer can say about a language so far, written to ``counts/score-<lang>.json``."""
    out: dict[str, Any] = {"lang": lang, "fit": D.read_counts(root, f"fit-{lang}")}
    frozen = D.read_counts(root, f"frozen-{lang}")
    out["frozen_sha256"] = frozen["sha256"] if frozen else None
    if frozen:
        out["check"] = frozen["check"]
        out["chain"] = chain(root, lang)
        decided = {st["method"] for st in out["chain"]["steps"] if st["verdict"] != R.PENDING}
        out["report_only"] = shared_scores(
            root, lang, [m for m in frozen["order"] if m not in decided]
        )
    write_counts(root, f"score-{lang}", out)
    return out


def lines(result: Mapping[str, Any]) -> list[str]:
    """The score as one fact a line, each with its own leading key. A verdict line carries exactly one verdict."""
    lang = result["lang"]
    out: list[str] = []
    f = result.get("fit")
    if f:
        out.append(
            f"SCORE-{lang}-FIT pairs={f['pairs']} counted={f['counted']} threshold={f['threshold']} "
            f"operating={f['operating']}"
        )
    for m, c in (result.get("check") or {}).get("methods", {}).items():
        out.append(
            f"SCORE-{lang}-CHECK-{m} read={c['read']} counted={c['counted']} dropped={'yes' if c['out'] else 'no'}"
        )
    ch = result.get("chain")
    if ch:
        out.append(f"SCORE-{lang}-ORDER order={','.join(ch['order']) or 'none'}")
        for st in ch["steps"]:
            out.append(
                f"SCORE-{lang}-STEP-{st['method']} verdict={st['verdict']} held_tail={st['n_tail']} "
                f"held_head={st['n_head']} tail1={st['tail1']} tail2={st['tail2']} head1={st['head1']} "
                f"planted1={st['planted1']} planted2={st['planted2']} head_claim={st['head_claim']} "
                f"need={st['need']} why={st['why']!r}"
            )
        out.append(
            f"SCORE-{lang}-RESULT state={ch['state']} adopted={ch['adopted']} "
            f"adopted_head_claim={ch['adopted_head_claim']} passed={','.join(ch['passed']) or 'none'}"
        )
    return out
