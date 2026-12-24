#!/usr/bin/env python3
"""The d3 probe THROUGH ``LLMClient.decide()`` — stamp d3-plumb-probe-v2 (session 142, lane d3-plumb).

WHAT IT IS. Plan lane F-PLUMB item 1: before deploy train T2 merges, one probe goes through the product's own client
to the gateway route, with checkable answers and the diagnostics. This is a LIVE call of the model plane. The lane
that wrote it never ran it; the controller or the owner runs it after review, from the stamped runline
(eval/reports/session-142/lanes/d3-plumb/runlines/d3-probe.sh), with the serving arrangement read first.

WHAT IT SENDS. Four decide calls (one per case below), nine questions, fanned out at the engine's cap and never
wider (owner ruling R-142-14: 4 in flight). Every string is synthetic; nothing from the corpus is read or sent.
No call is made to an engine host except the identity reads the owner ruled (R-142-17): the model list, the version
and the metrics, before and after.

THE CASES AND THEIR CHECKABLE ANSWERS (a 200 certifies nothing):

  parts     state: a bolt of steel and a nut of brass.
            yes_steel    "Is the bolt made of steel?"            P(yes) >= 0.9
            no_brass     "Is the bolt made of brass?"            P(yes) <= 0.1
            which_brass  choice of bolt / nut                    the choice is nut
  count     state: a shelf with exactly three red boxes.
            grade_count  score on none / one or two / three or more   the top level is the third
            yes_red      "Does the text say the boxes are red?"  P(yes) >= 0.9
  record    state: a JSON object (part valve, material bronze, pressure 16 bar) — a structured state.
            yes_bronze   "Is the material bronze?"               P(yes) >= 0.9
            no_plastic   "Is the material plastic?"              P(yes) <= 0.1
  negation  state: the pump did not start, the alarm sounded.
            no_started   "Did the pump start?"                   P(yes) <= 0.1
            which_sounded choice of alarm / pump                 the choice is alarm

AND FOR EVERY ANSWER: the diagnostics are present, the argmax is a label, and the label mass is >= 0.9. The response
must report a positive input token count. The model name a response echoes is REPORTED and never checked.

THE IDENTITY BRACKET. The engine's root, version and prefix-caching flag are read before the first call and must
equal km.toml [decide.pin]; they are read again after the last call and must be unchanged. Otherwise the run is VOID,
whatever the answers were.

THE DISPATCHER. By default every call asks admission under the stable name km-decide. A running dispatcher that does
not know that engine cannot forward the route: the probe then stops WITHOUT a call and says so. ``--dark`` sends the
calls to the gateway directly, with no admission — the only way before lane dispatch-d3 is deployed; the width is
then the only thing keeping the run within the cap.

EXIT CODES — each means ONE thing: 0 PASS · 1 FAIL (a checkable answer, a diagnostic or the token count; never a
traceback) · 2 VOID (identity unread, mismatched or changed) · 3 NOT-RUN (not configured, a width above the cap, a
dispatcher that cannot forward, a usage error) · 4 PLANE-ERROR (a call raised — an error the client raises on
purpose, or any other exception inside a call, which the report marks ``unexpected``) · 6 CRASH (the tool itself
raised outside a call: NOT a verdict about the plane; calls may have been sent, so the ledger rows are read first).
5 is never returned by the tool: it is the runline's "the post-state does not match".
Outputs under ``--out``: probe-report.json and probe-report.txt (its last line is ``PROBE-VERDICT <verdict>``). A
CRASH writes both when it can; when it cannot, stderr carries a line ``PROBE-CRASH <exception type>``. The report
holds the synthetic case ids, numbers, codes, identities and exception TYPE NAMES — no credential, no exception text.

Usage:  python eval/tools/d3probe/probe.py --out DIR [--dark] [--width N]
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.common.bounded_run import _fetch_dispatch_status
from km.common.config import (
    DECIDE_ALIAS,
    DECIDE_ROUTE_PATH,
    Config,
    ConfigError,
    decide_pin,
    decide_route,
    load_config,
)
from km.common.llm import (
    DecideAnswer,
    DecideError,
    DecideIdentity,
    DecideIdentityError,
    DecideQuestion,
    DecideResult,
    LLMClient,
    decide_choice,
    decide_reading,
    decide_score,
    decide_width,
    decide_yesno,
)

#: v2 = v1 with one meaning per exit code (review r1 of the lane, MINOR-2). Cases, bars and calls are those of v1.
STAMP = "d3-plumb-probe-v2"
#: The gateway-ledger purpose stamped on the probe's calls.
PURPOSE = "d3-plumb-probe"
#: A yes that must be yes / a yes that must be no. The route probe of record read 0.999877 and 0.000073.
P_YES_MIN = 0.9
P_YES_MAX = 0.1
#: The lowest label mass an answer may carry. The route probe of record read 1.0 on every question.
LABEL_MASS_MIN = 0.9

#: One code per verdict. 5 is left to the runline (its post-state check); an uncaught exception would be the
#: interpreter's exit 1 — the code of FAIL — so :func:`run_cli` and :func:`main` turn every one into CRASH.
EXIT = {"PASS": 0, "FAIL": 1, "VOID": 2, "NOT-RUN": 3, "PLANE-ERROR": 4, "CRASH": 6}


@dataclass(frozen=True)
class Case:
    cid: str
    state: str | dict[str, Any] | list[Any]
    questions: dict[str, DecideQuestion]
    #: qid -> (kind, value): ``p_yes_min`` / ``p_yes_max`` (a bar), ``choice`` (an option id), ``top_level`` (the
    #: index of the level that must carry the most probability).
    expect: dict[str, tuple[str, Any]]


def cases() -> tuple[Case, ...]:
    """The probe's cases. Synthetic by construction; the module docstring states each one."""
    return (
        Case(
            cid="parts",
            state="The bolt is made of steel. The nut is made of brass.",
            questions={
                "yes_steel": decide_yesno("Is the bolt made of steel?"),
                "no_brass": decide_yesno("Is the bolt made of brass?"),
                "which_brass": decide_choice(
                    "Which part is made of brass?", {"bolt": "the bolt", "nut": "the nut"}
                ),
            },
            expect={
                "yes_steel": ("p_yes_min", P_YES_MIN),
                "no_brass": ("p_yes_max", P_YES_MAX),
                "which_brass": ("choice", "nut"),
            },
        ),
        Case(
            cid="count",
            state="The shelf holds exactly three red boxes and no other boxes.",
            questions={
                "grade_count": decide_score(
                    "How many boxes does the text say the shelf holds?",
                    ["none", "one or two", "three or more"],
                ),
                "yes_red": decide_yesno("Does the text say the boxes are red?"),
            },
            expect={"grade_count": ("top_level", 2), "yes_red": ("p_yes_min", P_YES_MIN)},
        ),
        Case(
            cid="record",
            state={"part": "valve", "material": "bronze", "pressure_bar": 16},
            questions={
                "yes_bronze": decide_yesno("Is the material bronze?"),
                "no_plastic": decide_yesno("Is the material plastic?"),
            },
            expect={"yes_bronze": ("p_yes_min", P_YES_MIN), "no_plastic": ("p_yes_max", P_YES_MAX)},
        ),
        Case(
            cid="negation",
            state="The pump did not start. The alarm sounded.",
            questions={
                "no_started": decide_yesno("Did the pump start?"),
                "which_sounded": decide_choice(
                    "What sounded?", {"alarm": "the alarm", "pump": "the pump"}
                ),
            },
            expect={"no_started": ("p_yes_max", P_YES_MAX), "which_sounded": ("choice", "alarm")},
        ),
    )


def _answer_check(case: Case, qid: str, ans: DecideAnswer) -> dict[str, Any]:
    kind, value = case.expect[qid]
    ok = False
    observed: Any = None
    if kind == "p_yes_min":
        observed = ans.p_yes
        ok = ans.p_yes is not None and ans.p_yes >= float(value)
    elif kind == "p_yes_max":
        observed = ans.p_yes
        ok = ans.p_yes is not None and ans.p_yes <= float(value)
    elif kind == "choice":
        observed = ans.choice
        ok = ans.choice == value
    else:
        # The level that carries the most probability, named by the engine either by its index or by its label.
        levels = case.questions[qid].criteria
        label = levels[value] if isinstance(levels, tuple) else None
        top = (
            max(ans.probabilities, key=lambda k: ans.probabilities[k])
            if ans.probabilities
            else None
        )
        observed = {"top": top, "score": ans.score}
        ok = top is not None and top in (str(value), label)
    return {
        "case": case.cid,
        "qid": qid,
        "check": "answer",
        "ok": bool(ok),
        "expected": f"{kind} {value}",
        "observed": observed,
    }


def _diagnostics_check(case: Case, qid: str, ans: DecideAnswer) -> dict[str, Any]:
    ok = (
        ans.argmax_is_label is True
        and ans.label_mass is not None
        and ans.label_mass >= LABEL_MASS_MIN
    )
    return {
        "case": case.cid,
        "qid": qid,
        "check": "diagnostics",
        "ok": bool(ok),
        "expected": f"argmax_is_label true, label_mass >= {LABEL_MASS_MIN}",
        "observed": {"label_mass": ans.label_mass, "argmax_is_label": ans.argmax_is_label},
    }


def check_case(case: Case, result: DecideResult) -> list[dict[str, Any]]:
    """Every check of one case's result: each answer, each answer's diagnostics, and the token count."""
    rows: list[dict[str, Any]] = []
    for qid in case.questions:
        ans = result.answers[qid]
        rows.append(_answer_check(case, qid, ans))
        rows.append(_diagnostics_check(case, qid, ans))
    rows.append(
        {
            "case": case.cid,
            "qid": "",
            "check": "usage",
            "ok": isinstance(result.input_tokens, int) and result.input_tokens > 0,
            "expected": "input_tokens > 0",
            "observed": result.input_tokens,
        }
    )
    return rows


def _identity_dict(ident: DecideIdentity | None) -> dict[str, Any] | None:
    return dataclasses.asdict(ident) if ident is not None else None


def _default_client(config: Config) -> LLMClient:
    return LLMClient(config, purpose=PURPOSE)


def _control_root(dispatch_url: str) -> str:
    url = dispatch_url.rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


def _new_report(dark: bool) -> dict[str, Any]:
    """An empty report: every key the text record renders, and the verdict NOT-RUN until something says otherwise."""
    return {
        "tool": "eval/tools/d3probe/probe.py",
        "stamp": STAMP,
        "purpose": PURPOSE,
        "started_at": datetime.now(UTC).isoformat(),
        "route": DECIDE_ROUTE_PATH,
        "alias": DECIDE_ALIAS,
        "engine_model": None,
        "dark": dark,
        "width": None,
        "planned_calls": len(cases()),
        "decision_calls": 0,
        "identity": {"pin": None, "start": None, "end": None, "reason": None, "fields": []},
        "checks": [],
        "errors": [],
        "echoed_models": [],
        "verdict": "NOT-RUN",
        "reason": "",
    }


def run(
    config: Config,
    *,
    dark: bool,
    width: int | None,
    client_factory: Callable[[Config], LLMClient] | None = None,
    status_fetch: Callable[[str], dict | None] | None = None,
) -> dict[str, Any]:
    """Run the probe and return its report (``verdict`` is one of :data:`EXIT`). Never raises on a plane fault, and
    never because a CALL raised: every exception of a call is a row of the report (verdict PLANE-ERROR)."""
    fetch = status_fetch or _fetch_dispatch_status
    cfg = dataclasses.replace(config, dispatch_url=None) if dark else config
    the_cases = cases()
    report = _new_report(cfg.dispatch_url is None)

    def stop(verdict: str, reason: str) -> dict[str, Any]:
        report["verdict"], report["reason"] = verdict, reason
        report["finished_at"] = datetime.now(UTC).isoformat()
        return report

    try:
        route = decide_route(cfg)
        report["engine_model"] = route.engine_model
        report["identity"]["source"] = route.identity_source
        report["identity"]["pin"] = decide_pin(cfg)
    except ConfigError as exc:
        return stop("NOT-RUN", f"the d3 route is not configured in this checkout: {exc}")
    if cfg.dispatch_url:
        status = fetch(_control_root(cfg.dispatch_url))
        engines = status.get("engines") if isinstance(status, dict) else None
        if not isinstance(engines, dict) or DECIDE_ALIAS not in engines:
            return stop(
                "NOT-RUN",
                f"the running dispatcher does not serve {DECIDE_ALIAS} (or did not answer), so it cannot forward "
                f"{DECIDE_ROUTE_PATH}; until lane dispatch-d3 is deployed run with --dark (the gateway directly, "
                "no admission) — no call was made",
            )
    try:
        reading = decide_width(cfg, requested=width, fetch=fetch)
    except ConfigError as exc:
        return stop("NOT-RUN", f"no valid fan-out width: {exc}")
    report["width"] = reading.as_dict()

    results: dict[str, DecideResult] = {}
    client = (client_factory or _default_client)(cfg)

    def ask(case: Case) -> tuple[str, DecideResult | Exception]:
        try:
            return case.cid, client.decide(case.state, case.questions)
        # EVERY exception of a call is a row of the report: a traceback would be exit 1, the code of FAIL.
        except Exception as exc:  # noqa: BLE001
            return case.cid, exc

    bracket = None
    try:
        try:
            with decide_reading(cfg) as bracket:
                report["identity"]["start"] = _identity_dict(bracket.start)
                with ThreadPoolExecutor(max_workers=reading.k) as pool:
                    for cid, outcome in pool.map(ask, the_cases):
                        report["decision_calls"] += 1
                        if isinstance(outcome, Exception):
                            # The type name, a reason code and a status — never the exception's text.
                            planned = isinstance(outcome, DecideError)
                            report["errors"].append(
                                {
                                    "case": cid,
                                    "exception": type(outcome).__name__,
                                    "reason": getattr(outcome, "reason", None) if planned else None,
                                    "status": getattr(outcome, "status", None) if planned else None,
                                    "unexpected": not planned,
                                }
                            )
                        else:
                            results[cid] = outcome
        finally:
            client.close()
            if bracket is not None:
                report["identity"]["end"] = _identity_dict(bracket.end)
    except DecideIdentityError as exc:
        void = exc
    else:
        void = None

    for case in the_cases:
        if case.cid in results:
            report["checks"].extend(check_case(case, results[case.cid]))
    report["echoed_models"] = sorted(
        {r.echoed_model for r in results.values() if r.echoed_model is not None}
    )
    if void is not None:
        report["identity"]["reason"] = void.reason
        report["identity"]["fields"] = list(void.fields)
        return stop(
            "VOID", f"identity {void.reason}: {list(void.fields)} — the run certifies nothing"
        )
    if report["errors"]:
        unplanned = sum(1 for e in report["errors"] if e["unexpected"])
        note = (
            f" ({unplanned} with an unexpected exception — one the client does not raise on purpose)"
            if unplanned
            else ""
        )
        return stop(
            "PLANE-ERROR", f"{len(report['errors'])} of {len(the_cases)} calls raised{note}"
        )
    failed = [r for r in report["checks"] if not r["ok"]]
    if failed:
        return stop("FAIL", f"{len(failed)} of {len(report['checks'])} checks failed")
    return stop("PASS", f"{len(report['checks'])} checks passed on {len(the_cases)} calls")


def render(report: dict[str, Any]) -> str:
    """The text record. Its last line is the verdict line a runline matches."""
    ident = report["identity"]
    lines = [
        f"d3 probe through LLMClient.decide() — {report['stamp']} — {report.get('started_at')}",
        f"route {report['route']}  alias {report['alias']}  engine model {report['engine_model']}  "
        f"dark {report['dark']}",
        f"width {report['width']}",
        f"calls planned {report['planned_calls']}  sent {report['decision_calls']}",
        f"identity pin   {ident['pin']}",
        f"identity start {ident['start']}",
        f"identity end   {ident['end']}",
        f"identity reason {ident['reason']} fields {ident['fields']}",
        f"echoed model names (reported, never checked): {report['echoed_models']}",
    ]
    for row in report["checks"]:
        mark = "ok  " if row["ok"] else "FAIL"
        lines.append(
            f"  {mark} {row['case']}/{row['qid'] or '-'} {row['check']}: expected {row['expected']}; "
            f"observed {row['observed']}"
        )
    for err in report["errors"]:
        lines.append(f"  ERROR {err}")
    lines.append(f"reason: {report['reason']}")
    lines.append(f"PROBE-VERDICT {report['verdict']}")
    return "\n".join(lines) + "\n"


def run_cli(
    argv: list[str],
    *,
    config: Config | None = None,
    client_factory: Callable[[Config], LLMClient] | None = None,
    status_fetch: Callable[[str], dict | None] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="The d3 probe through LLMClient.decide().")
    parser.add_argument(
        "--out", required=True, help="directory for probe-report.json / probe-report.txt"
    )
    parser.add_argument(
        "--dark", action="store_true", help="the gateway directly, no dispatcher admission"
    )
    parser.add_argument(
        "--width", type=int, default=None, help="fan-out width; refused above the engine's cap"
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse leaves with 2 on a usage error, and 2 is VOID here (an identity verdict): a usage error is NOT-RUN.
        return EXIT["PASS"] if exc.code in (0, None) else EXIT["NOT-RUN"]
    out = Path(
        args.out
    ).resolve()  # resolved before anything else: a runline never depends on a later cd
    out.mkdir(parents=True, exist_ok=True)
    try:
        report = run(
            config or load_config(),
            dark=args.dark,
            width=args.width,
            client_factory=client_factory,
            status_fetch=status_fetch,
        )
    except Exception as exc:  # noqa: BLE001 — the tool's own failure is a verdict of its own, never exit 1 (= FAIL)
        traceback.print_exc()
        report = _new_report(args.dark)
        report.update(
            decision_calls=None,
            verdict="CRASH",
            reason=(
                f"the tool raised {type(exc).__name__} outside a decision call — this is NOT a verdict about the "
                "plane; decision calls may have been sent: read the gateway-ledger rows and the console"
            ),
            crash={"exception": type(exc).__name__},
            finished_at=datetime.now(UTC).isoformat(),
        )
    (out / "probe-report.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
    )
    text = render(report)
    (out / "probe-report.txt").write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return EXIT[report["verdict"]]


def main() -> int:
    try:
        return run_cli(sys.argv[1:])
    except Exception as exc:  # noqa: BLE001 — nothing could be written; still never the interpreter's exit 1
        traceback.print_exc()
        sys.stderr.write(
            f"PROBE-CRASH {type(exc).__name__} — no report was written; this is not a verdict\n"
        )
        return EXIT["CRASH"]


if __name__ == "__main__":
    raise SystemExit(main())
