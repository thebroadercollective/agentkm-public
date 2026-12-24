"""Score a record by the card's own rule: the reference implementation the cards name, loaded by path, pinned.

Every card's section 4 says "reference implementation eval/reports/session-142/lanes/d3-cards/instrument/d3card.py".
This module does not restate that rule: it loads that file, refuses it unless its bytes are the ones the cards were
written against (:data:`RULE_SHA256`), and calls it. So the harness and the cards cannot drift apart: a changed rule
is a changed hash, and a new card revision.

  * :func:`fit_dev` — the DEV fit of a trial with a DEV split (T1, T2): the rule's fitting rule on the DEV record's
    rows, its futility reading when off the grid, and the strict row guards on the DEV rows (card section 4: "The
    DEV rows must pass the row guards below, or it is NO READING"). The fit record is what the held-out leg needs
    and what the PREREG tag would freeze. T0 fits nothing.
  * :func:`read_heldout` — the WHOLE verdict rule on the held-out record: gates, row guards, the trial's guards, the
    drift guard (200 re-scores, seed 0) and the reading guards on the record's context, ``strict`` (a reading always
    runs strict). The thresholds are the frozen fit's: nothing is re-fitted here, and the fit must be the one every
    held-out leg of the record ran under (the sha256 each leg logged), made on this pack's DEV split under this card
    stamp and this rule. Below the rule's lines, one report-only line per language and gate (each card, section 6:
    per-language lines are counts only). Above them (``Scored.pins``), the sha256 of the record, the fit, the
    deviation pool and the rule, so a score is tied to its inputs by more than its printed thresholds.
  * :func:`load_deviations` — the rerun-noise pool of the drift guard, a JSON list of logit deviations, pinned by
    sha256 (the cards' pool is 250 deviations of real repeated d3 calls; the harness is handed it, it does not
    rebuild it).
"""

from __future__ import annotations

import functools
import hashlib
import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from d3trials.driver import fit_binding_problem, recorded_fit
from d3trials.record import record_bytes
from d3trials.spec import RULE_PATH, RULE_SHA256, TrialSpec, fit_bytes, fit_sha256
from km.common.config import decide_same_model

__all__ = ["RULE_PATH", "RULE_SHA256", "fit_bytes", "fit_sha256"]
_MODULE = "d3trials_card_rule"
REPS = 200
SEED = 0


@functools.lru_cache(maxsize=1)
def load_rule() -> Any:
    """The cards' reference rule module, refused unless its sha256 is :data:`RULE_SHA256`."""
    data = Path(RULE_PATH).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if got != RULE_SHA256:
        raise ValueError(
            f"the card rule at {RULE_PATH} has sha256 {got}, not the pinned {RULE_SHA256}"
        )
    spec = importlib.util.spec_from_file_location(_MODULE, RULE_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the card rule from {RULE_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE] = mod  # dataclasses resolve their annotations through sys.modules
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(_MODULE, None)
        raise
    return mod


def load_deviations(path: Path, sha256: str) -> list[float]:
    data = Path(path).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise ValueError(f"deviation pool {path} has sha256 {got}, not the pinned {sha256}")
    devs = json.loads(data.decode("utf-8"))
    if not isinstance(devs, list) or not devs:
        raise ValueError(f"deviation pool {path} is empty or not a list")
    if any(isinstance(x, bool) or not isinstance(x, int | float) for x in devs):
        raise ValueError(f"deviation pool {path} holds a value that is not a number")
    return [float(x) for x in devs]


def _check(spec: TrialSpec, rec: dict[str, Any], split: str) -> Any:
    rule = load_rule()
    if rec.get("trial") != spec.trial or rec.get("split") != split:
        raise ValueError(
            f"{spec.trial}: the record is of {rec.get('trial')} {rec.get('split')}, not {split}"
        )
    if (
        rec.get("card_stamp") != spec.card_stamp
        or rule.TRIALS[spec.trial].question_stamp != spec.card_stamp
    ):
        raise ValueError(
            f"{spec.trial}: the record's or the rule's question stamp is not the card's"
        )
    return rule


def fit_dev(spec: TrialSpec, dev_record: dict[str, Any]) -> dict[str, Any]:
    if not spec.needs_fit:
        raise ValueError(f"{spec.trial}: the card fits no threshold")
    rule = _check(spec, dev_record, "dev")
    rows = dev_record["rows"]
    f = rule.TRIALS[spec.trial].fit(rows)
    dev_guards = [[n, bool(ok)] for n, ok in rule.guards(rows, strict=True)]
    ctx = dev_record["context"]
    dev_guards.append(["no_request_error_left", ctx["request_errors"] == 0])
    # the serve the DEV answers came from: the same MODEL at both ends of every DEV leg (a void leg leaves the end
    # None); an engine-build move is report-only (EVAL.34)
    same = decide_same_model(ctx["identity_start"], ctx["identity_end"])
    dev_guards.append(["identity_same_start_and_end", same])
    usable = not f.off_grid and not f.futile and all(ok for _, ok in dev_guards)
    stopped = None if usable else ("FAIL" if f.futile else "NO READING")
    dev_sha = dev_record["pack"].get("dev_sha256")
    if dev_sha is None or dev_sha != dev_record["pack"].get("split_sha256"):
        raise ValueError(f"{spec.trial}: the DEV record carries no DEV split digest")
    return {
        "trial": spec.trial,
        "pack": dev_record["pack"]["name"],
        #: the manifest the DEV leg was read on (stage A); recorded, never compared: the held-out leg reads the
        #: stage-B manifest, and the fit binds to the DEV split's digest instead
        "manifest_sha256": dev_record["pack"]["manifest_sha256"],
        "dev_sha256": dev_sha,
        "dev_record_sha256": hashlib.sha256(record_bytes(dev_record)).hexdigest(),
        "dev_rows": len(rows),
        #: the serve the threshold was fitted under; the held-out leg and the scorer refuse another
        "identity": ctx["identity_start"],
        "rule_sha256": RULE_SHA256,
        "card_stamp": spec.card_stamp,
        "thr": dict(f.thr),
        "off_grid": list(f.off_grid),
        "band": [[name, list(lohi)] for name, lohi in f.band],
        "futile": f.futile,
        "dev_guards": dev_guards,
        "usable": usable,
        "stopped_verdict": stopped,
        # a fit on RECORDED answers (T3, card section 3) says so and pins its inputs; absent for every called DEV
        # split, so a T1 / T2 fit keeps its bytes
        **(
            {
                "dev_source": dev_record["dev_source"],
                "recorded_inputs": dev_record.get("recorded_inputs"),
            }
            if dev_record.get("dev_source") is not None
            else {}
        ),
    }


@dataclass(frozen=True)
class Scored:
    verdict: str
    #: the rule's lines, then the report-only lines
    lines: list[str]
    reading: Any
    #: the sha256 of the record, the fit, the deviation pool and the rule: the first lines of a score file
    pins: tuple[str, ...] = ()

    @property
    def all_lines(self) -> list[str]:
        return [*self.pins, *self.lines]


def read_heldout(
    spec: TrialSpec,
    record: dict[str, Any],
    fit_record: dict[str, Any] | None,
    deviations: list[float],
    *,
    deviations_sha256: str | None = None,
    compare_fit: dict[str, Any] | None = None,
) -> Scored:
    """``deviations_sha256`` is the pin the pool was loaded against (:func:`load_deviations`); without it the pin
    line names the sha256 of the list's canonical JSON and says so."""
    rule = _check(spec, record, spec.scored_split)
    trial = rule.TRIALS[spec.trial]
    if spec.needs_fit:
        if fit_record is None or fit_record.get("trial") != spec.trial:
            raise ValueError(
                f"{spec.trial}: the held-out record is read with its frozen DEV fit only"
            )
        why = fit_binding_problem(
            spec, fit_record, record["pack"]["name"], record["pack"].get("dev_sha256")
        )
        if why:
            raise ValueError(f"{spec.trial}: the fit and the record do not belong together: {why}")
        if fit_record.get("usable") is not True:
            raise ValueError(
                f"{spec.trial}: the fit stopped the trial ({fit_record.get('stopped_verdict')})"
            )
        if not decide_same_model(
            fit_record.get("identity"), record["context"]["identity_start"]
        ) and not recorded_fit(spec, fit_record):
            raise ValueError(
                f"{spec.trial}: the held-out record was read on another serve than the DEV fit was made under"
            )
        fsha = fit_sha256(fit_record)
        logged = sorted({str(lg.get("fit_sha256")) for lg in record.get("legs", [])})
        if logged != [fsha]:
            raise ValueError(
                f"{spec.trial}: the fit {fsha[:12]} is not the one every held-out leg of the record ran under "
                f"(logged: {[x[:12] for x in logged]})"
            )
        fit = rule.Fit(dict(fit_record["thr"]))
    else:
        fit = trial.fit([])
    rows = record["rows"]
    ctx = {k: record["context"].get(k) for k in rule.CONTEXT_KEYS}
    reading = rule.read_stable(
        trial, rows, fit, deviations, context=ctx, strict=True, reps=REPS, seed=SEED
    )
    lines = list(rule.render(f"{spec.trial} heldout", reading))
    for lang in record["strata"]:
        sub = [r for r in rows if r["lang"] == lang]
        for c in trial.counts(sub, dict(fit.thr)):
            k = int(c.k) if float(c.k).is_integer() else c.k
            n = int(c.n) if float(c.n).is_integer() else c.n
            lines.append(
                f"{spec.trial} heldout stratum {lang} gate {c.gid} | report-only count {k}/{n} "
                "(per-language lines are counts only; no language verdict is read)"
            )
    lines += report_lines(spec, rows, dict(fit.thr))
    if compare_fit is not None:
        # card T3 Rev 3: the recorded-DEV fit (session-141 answers) read beside the frozen fit, report-only
        cthr = dict(compare_fit["thr"])
        lines.append(
            f"{spec.trial} heldout report recorded-DEV fit (comparison) | thr {json.dumps(cthr, sort_keys=True)} "
            f"vs frozen {json.dumps(dict(fit.thr), sort_keys=True)}; report-only, never a gate"
        )
        for c in trial.counts(rows, cthr):
            lines.append(
                f"{spec.trial} heldout report recorded-DEV fit (comparison) gate {c.gid} | "
                f"{_num(c.k)}/{_num(c.n)}{' raw ' + c.raw if c.raw else ''}; report-only, never a gate"
            )
    calls = record.get("calls", {})
    nvar = calls.get("requests", {}).get("variant", 0)
    lines.append(
        f"{spec.trial} heldout report variant calls that differ from their main call | "
        f"{calls.get('variant_differs')} of {nvar} (the others sent the same bytes twice: {spec.variant_note} "
        "changes nothing on them); report-only, never a gate"
    )
    head = f"{spec.trial} heldout pin"
    if deviations_sha256 is None:
        dev_pin = (
            hashlib.sha256(json.dumps(deviations).encode("utf-8")).hexdigest()
            + " (of the list as handed in; no file pin given)"
        )
    else:
        dev_pin = deviations_sha256
    cross = ()
    if recorded_fit(spec, fit_record):
        assert fit_record is not None
        cross = (
            f"{head} fit source RECORDED answers (card section 3), serve {json.dumps(fit_record.get('identity'), sort_keys=True)}; "
            f"held-out serve {json.dumps(record['context']['identity_start'], sort_keys=True)}: "
            + (
                "CROSS-SERVE (the thresholds were fitted on another engine build: a named limit of the reading)"
                if not decide_same_model(
                    fit_record.get("identity"), record["context"]["identity_start"]
                )
                else "same serve"
            ),
        )
    pins = (
        f"{head} record sha256 {hashlib.sha256(record_bytes(record)).hexdigest()}",
        f"{head} fit sha256 {fit_sha256(fit_record) if fit_record is not None else 'none (the card fits nothing)'}",
        f"{head} deviations sha256 {dev_pin}",
        f"{head} rule sha256 {RULE_SHA256}",
        *cross,
    )
    return Scored(reading.verdict, lines, reading, pins)


def _f(x: float | None) -> str:
    return "none" if x is None else f"{x:.4f}"


def report_lines(spec: TrialSpec, rows: list[dict[str, Any]], thr: dict[str, float]) -> list[str]:
    """The report-only lines of card section 4 that the record alone can give. They never enter the verdict.
    T1: AUC of P(S) on supported sentences against each unsupported class. T2: AUC of d3 and of km-rerank inside
    the band, and the precision of km-rerank's top k per question at d3's own admission count k (the relative-floor
    candidate of OI-791); the km-rerank lines need the pack's optional ``rerank`` field. The other report-only
    lines of the cards need data the record does not carry (REPORT.txt of lane d3-harness, open points)."""
    rule = load_rule()
    head = f"{spec.trial} heldout report"
    tail = "report-only, never a gate"
    out: list[str] = []
    if spec.trial == "T1":
        pos = [r["p"] for r in rows if r["gold"] == 1]
        for cls in sorted({r["cls"] for r in rows if r["gold"] == 0}):
            neg = [r["p"] for r in rows if r["cls"] == cls]
            a = rule.auc(pos, neg)
            out.append(
                f"{head} auc supported vs {cls} | {_f(a)} ({len(pos)} vs {len(neg)}); {tail}"
            )
    if spec.trial == "T2":
        rel = [r for r in rows if r["gold"] == 1]
        non = [r for r in rows if r["gold"] == 0]
        a = rule.auc([r["p"] for r in rel], [r["p"] for r in non])
        out.append(f"{head} auc d3 | {_f(a)} ({len(rel)} relevant vs {len(non)}); {tail}")
        if rows and all(r.get("rerank") is not None for r in rows):
            ar = rule.auc([r["rerank"] for r in rel], [r["rerank"] for r in non])
            out.append(
                f"{head} auc km-rerank | {_f(ar)} ({len(rel)} relevant vs {len(non)}); {tail}"
            )
            t = thr["t_admit"]
            byq: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                byq.setdefault(r["cluster"], []).append(r)
            taken = hit = 0
            for q in sorted(byq):
                k = sum(1 for r in byq[q] if r["p"] >= t)
                top = sorted(byq[q], key=lambda r: (-r["rerank"], r["id"]))[:k]
                taken += len(top)
                hit += sum(r["gold"] for r in top)
            prec = hit / taken if taken else None
            out.append(
                f"{head} km-rerank top-k precision at d3's admission count | {_f(prec)} ({hit} of {taken}); {tail}"
            )
        else:
            out.append(
                f"{head} auc km-rerank | not read: the pack carries no rerank score on every row; {tail}"
            )
    if spec.trial == "T3":
        out += _t3_report_lines(rule, rows, thr, head, tail)
    return out


def _t3_report_lines(
    rule: Any, rows: list[dict[str, Any]], thr: dict[str, float], head: str, tail: str
) -> list[str]:
    """Card T3 section 4, report-only: the gates per DRAW stratum (the strata the gates are weighted by, as raw
    counts inside each stratum); AUC per script pair; reject precision at the set's own mix and at cert-2's 28 % SAME
    (from the class-conditional reject rates: a property of the mix, never gated)."""
    out: list[str] = []
    trial = rule.TRIALS["T3"]
    for st in sorted({str(r.get("stratum")) for r in rows}):
        sub = [r for r in rows if str(r.get("stratum")) == st]
        for c in trial.counts(sub, thr):
            raw = c.raw or f"{_num(c.k)}/{_num(c.n)}"
            out.append(f"{head} draw stratum {st} gate {c.gid} | raw {raw}; {tail}")
    for lang in sorted({r["lang"] for r in rows}):
        sub = [r for r in rows if r["lang"] == lang]
        pos = [r["p"] for r in sub if r["gold"] == 1]
        neg = [r["p"] for r in sub if r["gold"] == 0]
        out.append(
            f"{head} auc same vs different script pair {lang} | {_f(rule.auc(pos, neg))} "
            f"({len(pos)} vs {len(neg)}); {tail}"
        )
    tr = thr["t_reject"]
    same = [r for r in rows if r["gold"] == 1]
    diff = [r for r in rows if r["gold"] == 0]
    rej_same = sum(1 for r in same if r["p"] <= tr)
    rej_diff = sum(1 for r in diff if r["p"] <= tr)
    own = rej_diff / (rej_diff + rej_same) if rej_diff + rej_same else None
    at28 = None
    if same and diff:
        fnr, tnr = rej_same / len(same), rej_diff / len(diff)
        den = 0.72 * tnr + 0.28 * fnr
        at28 = 0.72 * tnr / den if den else None
    out.append(
        f"{head} reject precision | at the set's own mix {_f(own)} ({rej_diff} of {rej_diff + rej_same} "
        f"rejected pairs DIFFERENT, unweighted); at 28 % SAME {_f(at28)}; {tail}"
    )
    return out


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.1f}"
