"""d3 SUPPORT-QUESTION legs: ask d3 about claim-support states, through the gateway only, inside the identity bracket.

ONE driver for two readings (controller decisions D-779 (3) and D-782; review REVIEW-D3PROMPT-fable.txt J5 / D3):
  * mode ``trial``    — the support-question trial of lane s143-d3prompt (owner R-143-102; CARD and PREREG under
    eval/reports/session-143/lanes/s143-d3prompt/): ONE request per unit carrying the four questions V0..V3 on the
    same state, sent TWICE (sending 1, then sending 2 after all of sending 1); on the SMOKE units (the first
    ``--smoke`` / languages units of EACH language) the recorded question is ALSO sent ALONE, as the recorder sent it;
  * mode ``recorded`` — the judge check's PART R d3 leg (lane s143-judgecard, PREREG r3 section 8): ONE request per
    unit carrying the recorded question alone, and a seeded repeat slice (about ``--repeat-share`` of the units, by
    a hash: not an exact count) sent a second time.

    python eval/tools/d3trials/supportq.py run   --mode trial --units U --units-counts UC --run-root RUN
                                                 --variants V --variants-sha256 H --expect-v0-sha256 H
                                                 --expect-pin-digest D [--width 4] [--smoke 12]
                                                 [--until smoke|sending1|end] [--call-cap N] [--repeat-share 0.2]
    python eval/tools/d3trials/supportq.py guard --units U --run-root RUN --rule R --rule-sha256 H [--smoke-only]
    python eval/tools/d3trials/supportq.py score --units U --run-root RUN --rule R --rule-sha256 H
                                                 --labels L --labels-counts LC --label-state en=PASS
                                                 --label-state ru=OPEN ... --out OUT [--reps 2000]
    python eval/tools/d3trials/supportq.py answers --units U --run-root RUN --out OUT        (mode recorded: p per unit)
    (OI-1108, lane s144-oi1108) `run --mode recorded --site cite_precheck`: units whose state is the site's TEXT
    (km.decide.state's cite_precheck template, state_sha256 = sha256 of that text), asked the site's own question under
    its recorder id (cite.supported.v1), read back as V0; every other use keeps the default --site support.

THE TRIAL'S TWO INPUT FILES ARE WRITTEN BY THE JUDGE CHECK'S KIT (scripts/oi681/jc_kit.py; its PREREG section 3.12):
  * the UNITS FILE ``local-only/trial/units-t<N>.jsonl`` (`trial-units`): one line per staged, STATE-MATCHED unit of
    tranches 1..N, keys exactly ``unit, lang, doc, state, state_sha256, recorded_p, group, w, judge_S`` in that
    order. It is CUMULATIVE: a later tranche gives a new file over tranches 1..N, and the SAME run root is continued
    with it (the calls already answered are never sent again; a file that is not an extension is refused). Its
    stamp ``counts/trial-units-t<N>.json`` (``--units-counts``) is REQUIRED: the tool refuses a units file whose
    sha256, row count or keys are not the stamp's, and reads the state-match counts per language from it (the units
    left out as unmatched are counted there, not here). Nothing is defaulted: a line with other keys, a missing or
    mis-typed field, or a state that does not hash to its ``state_sha256`` REFUSES the file. ``w`` may be 0.0.
  * the LABEL FILE ``local-only/trial/labels.jsonl`` (`trial-labels`): keys exactly ``unit, lang, resolved``, only
    the languages that have a STOP RECORD. Its stamp ``counts/trial-labels.json`` (``--labels-counts``) is REQUIRED:
    another file (a per-language ``labels-<lang>.jsonl`` of that check, which exists before its stop) is refused by
    its sha256 and by its keys. The stamp's three sets (``languages_stopped``, ``ended_without_labels``,
    ``languages_open``) must be of the contract's shape, disjoint and cover the four languages. A language given
    as PASS must be among the stopped ones, one given as FAIL among the stopped ones or those ENDED WITHOUT
    LABELS, one given as OPEN among the open ones; only a PASS language's labels are joined, and only when the units file reaches
    that language's last staging (labelled units that are not in the units file may not outnumber the units the
    units stamp counts as unmatched: no reading on a prefix).
Mode ``recorded`` units need ``unit, lang, doc, state, state_sha256`` only; a unit whose state does not hash is not
sent and is counted.

WHAT IS WRITTEN (under RUN/local-only/): plan.json (the calls, bound to the units file's sha256, the question stamps
and whether the plane was live), results.jsonl (one line per attempt: ids, the answers' numbers and diagnostics, or
the error class; NEVER the state, never text), legs.jsonl (an open and a close line per leg with the serve's identity
at both ends). RESUME by running the same command: a call that has an answer or a row-level error is never sent
again; a call whose only lines are PLANE-UNAVAILABLE errors (an outage) IS sent again. Exit status of ``run``: 0 the
leg closed; 3 VOID (the serve was not the pinned one or moved); 4 REFUSED before any call; 5 INTERRUPTED (the plane
went down or the leg was stopped; resume).

The rule (scoring and the instrument state) and the trial's question texts are NOT here: they are loaded by path
and refused under another sha256 (the PREREG pins both; the precedent is d3trials.spec.RULE_PATH).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import importlib.util
import json
import sys
import threading
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from d3trials import driver  # noqa: E402
from d3trials.contract import Plane, Question  # noqa: E402
from d3trials.spec import wire_sha256  # noqa: E402
from km.common.config import DECIDE_PIN_BUILD_FIELDS, decide_same_model  # noqa: E402
from km.common.jsonl import jsonl_lines  # noqa: E402
from km.decide import sites as S  # noqa: E402
from km.decide.state import SUPPORT_STATE_KEYS, render_support  # noqa: E402

MODES = ("trial", "recorded")
#: the recorder sites a unit file may hold (OI-1108, lane s144-oi1108): support (the default, every earlier use) and
#: cite_precheck (mode recorded only; the state is the site's TEXT, state._built's template, hashed by its own rule)
SITES = ("support", "cite_precheck")
TRIAL_ARMS = ("V0", "V1", "V2", "V3")
FIRST_CLASS = ("en", "ru", "zh", "fa")
#: the judge check's PREREG section 3.12: the keys of the trial's two files, exactly these, in this order
TRIAL_UNIT_KEYS = (
    "unit",
    "lang",
    "doc",
    "state",
    "state_sha256",
    "recorded_p",
    "group",
    "w",
    "judge_S",
)
TRIAL_LABEL_KEYS = ("unit", "lang", "resolved")
TRIAL_LABEL_FILE = "local-only/trial/labels.jsonl"
#: the label stamp's three language sets (the judge check's PREREG 3.12): disjoint, and they cover the four
#: languages. ENDED_FIELD names the languages that check ENDED WITHOUT LABELS (no stop record will ever exist for
#: them): a list, in the order en, ru, zh, fa, of objects with exactly ENDED_KEYS (attestation s2, decision (a)).
STOPPED_FIELD, ENDED_FIELD, OPEN_FIELD = (
    "languages_stopped",
    "ended_without_labels",
    "languages_open",
)
ENDED_KEYS = ("lang", "reason", "guards_missed", "gross_stop", "decision")
END_REASONS = ("guard_fail", "g2_fail_after_audit", "no_reading")
END_GUARDS = ("G1_planted_catch", "G2_control_S", "G3_agreement")
LABELS = ("S", "P", "U", "J")
LABEL_STATES = (
    "PASS",
    "FAIL",
    "OPEN",
)  # OPEN = the judge check has not stopped the language: no label is joined
UNTIL = ("smoke", "sending1", "end")
PLAN_FIXED = (
    "mode",
    "question_sha256",
    "smoke",
    "repeat_share",
    "plane",
)  # what an extension may never change
EXIT_VOID, EXIT_REFUSED, EXIT_INTERRUPTED = 3, 4, 5
Unit = dict[str, Any]


class Refused(ValueError):
    """Nothing was sent or read: a pin, a stamp, a plan or an input did not match. Never a default."""


@dataclass(frozen=True)
class Call:
    cid: str
    unit: str
    sending: int
    kind: str  # "main" | "v0_alone" | "repeat"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_pinned(path: Path, sha256: str, name: str) -> ModuleType:
    """A module loaded BY PATH and refused unless its bytes hash to the pin."""
    got = sha256_file(path)
    if got != sha256:
        raise Refused(f"{path.name}: sha256 {got[:16]} is not the pinned {sha256[:16]}")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Refused(f"{path}: not loadable")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _json(path: Path, what: str) -> dict[str, Any]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"{what} {Path(path).name}: not readable ({type(exc).__name__})") from exc
    if not isinstance(doc, dict):
        raise Refused(f"{what} {Path(path).name}: not a JSON object")
    return doc


def load_units(path: Path, mode: str, site: str = "support") -> tuple[list[Unit], dict[str, Any]]:
    """(the units d3 is asked about, counts). Mode trial reads the judge kit's units file (its PREREG 3.12) and
    REFUSES it on anything else: a line with other keys, a missing or mis-typed field, a state without the
    recorder's three keys or that does not hash to its state_sha256 (that file holds state-matched units only; a
    guard read on no recorded p would pass on nothing). Mode recorded needs the five state fields and does not send
    a unit whose state does not hash (counted)."""
    units: list[Unit] = []
    counts: dict[str, Any] = {"lines": 0, "by_language": {}, "state_mismatch": 0, "state_shape": 0}
    seen: set[str] = set()
    for n, line in enumerate(jsonl_lines(Path(path).read_text(encoding="utf-8")), 1):
        if not line.strip():
            continue
        u = json.loads(line)
        if mode == "trial" and tuple(u) != TRIAL_UNIT_KEYS:
            odd = sorted(set(u) ^ set(TRIAL_UNIT_KEYS))
            raise Refused(
                f"units file line {n}: keys differ from the contract's {odd or '(their order)'}"
            )
        for key in ("unit", "lang", "doc", "state", "state_sha256"):
            if u.get(key) in (None, ""):
                raise Refused(f"units file line {n}: no {key!r}")
        if mode == "trial":
            ok = {
                "unit": isinstance(u["unit"], str),  # 3.12: the record id "as a string"
                "lang": u["lang"] in FIRST_CLASS,
                "recorded_p": _num(u["recorded_p"]) and 0.0 <= float(u["recorded_p"]) <= 1.0,
                "group": u["group"] in ("A", "B", "C"),
                "w": _num(u["w"])
                and float(u["w"]) >= 0.0,  # 0.0 is a value (a document with no judged claim)
                "judge_S": isinstance(u["judge_S"], bool),
            }
            bad = sorted(k for k, v in ok.items() if not v)
            if bad:
                raise Refused(
                    f"units file line {n}: {bad} mis-typed or out of range (nothing is defaulted)"
                )
        uid, lang = str(u["unit"]), str(u["lang"])
        if uid in seen:
            raise Refused(f"units file: unit {uid!r} appears twice")
        seen.add(uid)
        counts["lines"] += 1
        state = u["state"]
        if site == "cite_precheck":
            # the site's state is the TEXT the drainer sends (state._built): its hash is sha256 of that text
            shape = isinstance(state, str) and state.startswith("SENTENCE: ")
            hashed = S.sha256_hex(state) if shape else None
        else:
            shape = isinstance(state, Mapping) and frozenset(state) == SUPPORT_STATE_KEYS
            hashed = S.sha256_hex(S.canonical_json(S.strip_nul(dict(state)))) if shape else None
        if not shape or hashed != u["state_sha256"]:
            if mode == "trial":
                raise Refused(
                    f"units file line {n}: the state does not hash to its state_sha256 (state-matched units only)"
                )
            counts["state_mismatch" if shape else "state_shape"] += 1
            continue
        counts["by_language"][lang] = counts["by_language"].get(lang, 0) + 1
        units.append(u)
    return units, counts


def read_units_stamp(
    stamp_path: Path, units_path: Path, counts: dict[str, Any]
) -> dict[str, dict[str, int]]:
    """The judge kit's stamp of a trial units file (counts/trial-units-t<N>.json), checked against the file: sha256,
    rows, keys and the rows of each language. Returns per language {staged, rows, not_state_matched, skipped}: the
    state-match counts are the KIT's (the unmatched units are not in the units file)."""
    doc = _json(stamp_path, "units stamp")
    if doc.get("sha256") != sha256_file(units_path):
        raise Refused("the units file is not the one its stamp names (sha256)")
    if tuple(doc.get("keys") or ()) != TRIAL_UNIT_KEYS or doc.get("rows") != counts["lines"]:
        raise Refused(
            "the units stamp names other keys or another row count than the units file has"
        )
    langs = doc.get("languages")
    if not isinstance(langs, dict) or {lg for lg, c in langs.items() if c.get("rows")} != set(
        counts["by_language"]
    ):
        raise Refused("the units stamp and the units file hold different languages")
    out: dict[str, dict[str, int]] = {}
    for lg, c in sorted(langs.items()):
        got = {k: c.get(k, 0) for k in ("staged", "rows", "not_state_matched", "skipped")}
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in got.values()):
            raise Refused(f"the units stamp's counts of {lg} are not counts")
        if (
            got["rows"] != counts["by_language"].get(lg, 0)
            or got["staged"] != got["rows"] + got["not_state_matched"]
        ):
            raise Refused(
                f"the units stamp's counts of {lg} do not add up to the units file's lines"
            )
        out[lg] = got
    return out


def build_questions(
    plane: Plane, mode: str, variants: ModuleType | None, site: str = "support"
) -> dict[str, Question]:
    """The questions of a request. V0 is ALWAYS the recorder's own text for the site (km.decide.sites.question_for)."""
    qs: dict[str, Question] = {"V0": plane.yesno(S.question_for(site).instructions)}
    if mode == "trial":
        if variants is None:
            raise Refused("mode trial needs the pinned variants module")
        qs["V1"] = plane.yesno(variants.V1_STRICT)
        qs["V2"] = plane.yesno(variants.V2_MIRROR)
        qs["V3"] = plane.choice(variants.V3_CHOICE, variants.V3_OPTIONS)
    return qs


def smoke_units(units: list[Unit], smoke: int) -> list[Unit]:
    """The smoke units: the first ``smoke // languages`` units of EACH language, in the file's order (re-review r6).
    The kit's units file is ordered by position in the draw, then language, so these are the same units in every
    later, longer file."""
    if smoke <= 0:
        return []
    langs = list(dict.fromkeys(str(u["lang"]) for u in units))
    per = max(1, smoke // max(1, len(langs)))
    out: list[Unit] = []
    for lg in langs:
        out += [u for u in units if str(u["lang"]) == lg][:per]
    return out


def plan_calls(
    units: list[Unit], mode: str, *, smoke: int, repeat_share: float, seed: str
) -> tuple[list[Call], dict[str, int]]:
    """(the calls, where each ``--until`` stage ends). Deterministic and content-derived: a call's id depends on the
    mode, the unit, its state hash, the sending and the kind, never on the file it came from. trial: THE SMOKE LEG
    FIRST — the smoke units' packed request, then the same units with V0 alone — then sending 1 of the other units,
    then sending 2 of every unit. recorded: sending 1 of every unit, then a second sending of the seeded repeat slice."""

    def call(u: Unit, sending: int, kind: str) -> Call:
        cid = hashlib.sha256(
            "\x1f".join((mode, str(u["unit"]), str(u["state_sha256"]), str(sending), kind)).encode()
        ).hexdigest()[:24]
        return Call(cid, str(u["unit"]), sending, kind)

    if mode == "trial":
        first = smoke_units(units, smoke)
        ids = {str(u["unit"]) for u in first}
        calls = [call(u, 1, "main") for u in first] + [call(u, 1, "v0_alone") for u in first]
        n_smoke = len(calls)
        calls += [call(u, 1, "main") for u in units if str(u["unit"]) not in ids]
        n_s1 = len(calls)
        calls += [call(u, 2, "main") for u in units]
    else:
        calls = [call(u, 1, "main") for u in units]
        n_smoke = n_s1 = len(calls)
        calls += [
            call(u, 2, "repeat")
            for u in units
            if S.unit_hash(seed, "repeat", str(u["unit"])) < repeat_share
        ]
    return calls, {"smoke": n_smoke, "sending1": n_s1, "end": len(calls)}


def _out(run_root: Path) -> Path:
    out = Path(run_root) / "local-only"
    out.mkdir(parents=True, exist_ok=True)
    return out


def _settled(lines: list[dict[str, Any]]) -> set[str]:
    """The calls never sent again: those with an answer or a ROW-level error. A call whose only lines are
    plane-unavailable errors (an outage) is sent again on a resume (re-review r2)."""
    return {ln["cid"] for ln in lines if not ln.get("plane_down")}


def _bind_plan(out: Path, plan: dict[str, Any], calls: list[Call]) -> None:
    """Write the plan, or accept the one on disk. The SAME plan is a resume. A plan on a LONGER units file is an
    EXTENSION (the kit's units file is cumulative, PREREG 3.12 of the judge check) and is accepted only when the
    fixed fields are unchanged and every call this run root has recorded is a call of the new plan. Anything else is
    another plan and is refused."""
    plan_file = out / "plan.json"
    if plan_file.exists():
        old = _json(plan_file, "plan")
        if {k: v for k, v in old.items() if k != "extends"} == plan:
            return
        results = out / "results.jsonl"
        recorded = {ln["cid"] for ln in driver.read_lines(results)} if results.exists() else set()
        changed = any(old.get(k) != plan[k] for k in PLAN_FIXED)
        if changed or old["calls"] > plan["calls"] or not recorded <= {c.cid for c in calls}:
            raise Refused(
                "this run root holds another plan (questions, plane or shape changed, or the units file is not an "
                "extension of the one it was planned on): use a new run root"
            )
        plan = {**plan, "extends": [*old.get("extends", []), old["units_sha256"]]}
    plan_file.write_text(json.dumps(plan, sort_keys=True, indent=1) + "\n", encoding="utf-8")


def run_leg(
    plane: Plane,
    run_root: Path,
    units_path: Path,
    mode: str,
    *,
    units_stamp: Path | None = None,
    variants: ModuleType | None = None,
    expect_v0_sha256: str,
    requested_width: int | None = None,
    smoke: int = 0,
    repeat_share: float = 0.2,
    until: str = "end",
    call_cap: int | None = None,
    read_timeout_s: float | None = None,
    plane_kind: str = "stub",
    site: str = "support",
) -> dict[str, Any]:
    """Send every planned call up to the ``until`` stage that is not settled yet, inside ONE identity bracket, at the
    resolver's width. Returns the leg's close line. Raises :class:`Refused`, ``driver.LegVoid``, ``driver.PlaneDown``."""
    if mode not in MODES or until not in UNTIL:
        raise Refused(f"mode must be one of {MODES} and until one of {UNTIL}")
    if site not in SITES or (site != "support" and mode != "recorded"):
        raise Refused(
            f"site must be one of {SITES}; a site other than support runs in mode recorded only"
        )
    units, counts = load_units(units_path, mode, site)
    state_match = None
    if mode == "trial":
        if units_stamp is None:
            raise Refused(
                "mode trial needs the units file's stamp (--units-counts: counts/trial-units-t<N>.json)"
            )
        state_match = read_units_stamp(units_stamp, units_path, counts)
    questions = build_questions(plane, mode, variants, site)
    stamps = {qid: wire_sha256(q.body()) for qid, q in questions.items()}
    if stamps["V0"] != expect_v0_sha256:
        raise Refused(
            f"the recorded question's stamp {stamps['V0'][:16]} is not the expected {expect_v0_sha256[:16]}"
        )
    calls, stages = plan_calls(
        units, mode, smoke=smoke, repeat_share=repeat_share, seed="d3-supportq-v1"
    )
    if call_cap is not None and len(calls) > call_cap:
        raise Refused(f"{len(calls)} planned calls are over the call cap {call_cap}")
    out = _out(run_root)
    plan = {
        "mode": mode,
        **(
            {"site": site} if site != "support" else {}
        ),  # a support run root's plan stays byte-identical
        "units_sha256": sha256_file(units_path),
        "question_sha256": stamps,
        "calls": len(calls),
        "stages": stages,
        "smoke": smoke,
        "repeat_share": repeat_share,
        "plane": plane_kind,
        "unit_counts": {**counts, "sendable": len(units)},
        "state_match": state_match,
    }
    _bind_plan(out, plan, calls)
    results = out / "results.jsonl"
    done = _settled(driver.read_lines(results)) if results.exists() else set()
    todo = [c for c in calls[: stages[until]] if c.cid not in done]
    width = plane.width(requested_width)
    k = width.k
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise Refused(f"the resolver gave width {k!r}")
    by_unit = {str(u["unit"]): u for u in units}
    alone = {"V0": questions["V0"]}
    #: the drainer asks {question_id: question} (drainer._call); the site mode sends the same key and reads it as V0
    site_qid = S.QUESTION_IDS[site] if site != "support" else None
    lock = threading.Lock()
    answered = [0]
    streak = [0]
    leg_id = uuid.uuid4().hex[:16]

    def send(c: Call) -> None:
        raw = by_unit[c.unit]["state"]
        state = render_support(raw) if site == "support" else str(raw)
        qs = alone if c.kind == "v0_alone" else questions
        if site_qid is not None:
            qs = {site_qid: questions["V0"]}
        line: dict[str, Any] = {
            "cid": c.cid,
            "unit": c.unit,
            "sending": c.sending,
            "kind": c.kind,
            "leg": leg_id,
        }
        down = False
        try:
            res = plane.decide(state, qs, read_timeout_s=read_timeout_s)
        except plane.request_errors as exc:
            down = isinstance(exc, plane.unavailable_error)
            line.update(
                error=type(exc).__name__,
                reason=getattr(exc, "reason", None),
                status=getattr(exc, "status", None),
                plane_down=down,
            )
        else:
            got = res.answers
            if site_qid is not None:
                got = {"V0": res.answers[site_qid]}
            line["answers"] = {qid: driver.answer_dict(a) for qid, a in got.items()}
        with lock:
            with results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
            answered[0] += "answers" in line
            streak[0] = streak[0] + 1 if down else 0
            stop = streak[0] >= driver.PLANE_DOWN_STREAK
        if stop:
            raise driver.PlaneDown(
                f"{driver.PLANE_DOWN_STREAK} plane-unavailable errors in a row: resume once the plane answers"
            )

    leg: dict[str, Any] = {
        "event": "close",
        "leg": leg_id,
        "mode": mode,
        "until": until,
        "to_send": len(todo),
        "width": width.as_dict(),  # PLANE.13: the concurrency of the leg is logged
        "identity_start": None,
        "identity_end": None,
        "void": False,
        "interrupted": False,
        "question_sha256": stamps,
        "started_at": driver._now(),
    }
    holder: list[Any] = []
    try:
        with plane.bracket() as reading:
            holder.append(reading)
            leg["identity_start"] = reading.start.pinned()
            opened = {
                "event": "open",
                "leg": leg_id,
                "identity_start": leg["identity_start"],
                "started_at": leg["started_at"],
            }
            driver._append(out, opened)
            _fan_out(todo, k, send)
        end = holder[0].end
        leg["identity_end"] = end.pinned() if end is not None else None
    except plane.identity_error as exc:
        leg["void"] = True
        leg["void_reason"] = getattr(exc, "reason", type(exc).__name__)
        _close(out, leg, answered[0])
        raise driver.LegVoid(
            "the serve is not the pinned serve or moved during the leg (VOID)"
        ) from exc
    except BaseException as exc:
        leg["interrupted"] = True
        leg["stop_reason"] = (
            "plane_down" if isinstance(exc, driver.PlaneDown) else type(exc).__name__
        )
        if holder and holder[0].end is not None:
            leg["identity_end"] = holder[0].end.pinned()
        _close(out, leg, answered[0])
        raise
    _close(out, leg, answered[0])
    return leg


def _fan_out(calls: list[Call], k: int, send: Callable[[Call], None]) -> None:
    """At most k calls in flight (PLANE.13); the first exception cancels every call not yet started and is re-raised
    (driver._fan_out's rule, for this module's own Call type)."""
    if not calls:
        return
    ex = ThreadPoolExecutor(max_workers=k, thread_name_prefix="d3supportq")
    try:
        futs = [ex.submit(send, c) for c in calls]
        finished, _pending = wait(futs, return_when=FIRST_EXCEPTION)
        for f in finished:
            if not f.cancelled() and f.exception() is not None:
                exc = f.exception()
                assert exc is not None
                raise exc
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


def _close(out: Path, leg: dict[str, Any], answered: int) -> None:
    leg["ended_at"] = driver._now()
    leg["answered"] = answered
    driver._append(out, leg)


def sending_live_rate(
    legs: list[dict[str, Any]], lines: list[dict[str, Any]]
) -> dict[str, dict[str, Any] | None]:
    """PREREG r2 (the cache tell): per sending, the client wall seconds per answered request at the leg's width,
    from the run root's own files. Only CLEAN legs count: closed, not interrupted, not void, and every result line
    of the leg is of that one sending and kind ``main`` (a leg that mixes sendings, or the smoke leg with its
    ``v0_alone`` calls, is left out). seconds_per_request = sum(leg seconds x width k) / sum(answered lines); with
    no clean leg, or clean legs of different widths, the sending's entry is None. ``coverage`` is the share of that
    sending's answered ``main`` calls that lie in the clean legs. The rule decides what this evidence means."""
    by_leg: dict[str, set[tuple[int, str]]] = {}
    answered_in: dict[str, int] = {}
    answered_all = {1: 0, 2: 0}
    for ln in lines:
        lid = str(ln.get("leg"))
        by_leg.setdefault(lid, set()).add((int(ln["sending"]), str(ln["kind"])))
        if "answers" in ln:
            answered_in[lid] = answered_in.get(lid, 0) + 1
            if ln["kind"] == "main" and ln["sending"] in answered_all:
                answered_all[int(ln["sending"])] += 1
    out: dict[str, dict[str, Any] | None] = {}
    for s in (1, 2):
        secs = 0.0
        n = 0
        widths: set[int] = set()
        used = 0
        for cl in legs:
            if cl.get("event") != "close" or cl.get("interrupted") or cl.get("void"):
                continue
            lid = str(cl.get("leg"))
            if by_leg.get(lid) != {(s, "main")} or not answered_in.get(lid):
                continue
            try:
                dur = (
                    _dt.datetime.fromisoformat(str(cl["ended_at"]))
                    - _dt.datetime.fromisoformat(str(cl["started_at"]))
                ).total_seconds()
                k = (cl.get("width") or {}).get("k")
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            if not isinstance(k, int) or isinstance(k, bool) or k <= 0 or dur <= 0:
                continue
            widths.add(k)
            secs += dur * k
            n += answered_in[lid]
            used += 1
        if not used or len(widths) != 1 or not answered_all[s]:
            out[str(s)] = None
            continue
        out[str(s)] = {
            "seconds_per_request": round(secs / n, 4),
            "width": next(iter(widths)),
            "clean_legs": used,
            "answered_in_clean_legs": n,
            "coverage": round(n / answered_all[s], 4),
        }
    return out


# ------------------------------------------------------------------------------------------------- reading a run root
def read_run(
    run_root: Path, units_path: Path, rule: ModuleType, smoke_only: bool = False
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(items for the rule, the label-free run facts of ``rule.guard_state``) of a trial run root and the units file
    it was LAST planned on. Sending 1 is the scored one. The state-match yield is PER LANGUAGE, from the kit's stamp
    (matched rows over staged units of the tranches in the file); the units of a language under the rule's floor are
    left out of every figure. ``smoke_only`` reads the SMOKE LEG alone, so the guard can read FAIL on a broken run
    before the main leg exists."""
    arms = TRIAL_ARMS
    out = _out(run_root)
    if not (out / "plan.json").exists():
        raise Refused(f"{run_root}: no plan (nothing was sent from this run root)")
    plan = _json(out / "plan.json", "plan")
    if plan["mode"] != "trial":
        raise Refused(
            "guard and score read mode trial only (mode recorded has no recorded reference: use answers)"
        )
    if plan["units_sha256"] != sha256_file(units_path):
        raise Refused("the units file is not the one its run root was last planned on")
    units, _counts = load_units(units_path, "trial")
    if smoke_only:
        if not plan.get("smoke"):
            raise Refused("the run root was planned with no smoke leg")
        units = smoke_units(units, plan["smoke"])
    lines = driver.read_lines(out / "results.jsonl") if (out / "results.jsonl").exists() else []
    got: dict[tuple[str, int, str], dict[str, Any]] = {}
    for ln in lines:  # an answer wins over an earlier outage line of the same call
        key = (ln["unit"], ln["sending"], ln["kind"])
        if key not in got or "answers" in ln:
            got[key] = ln
    items: list[dict[str, Any]] = []
    diag = {a: {"label_mass_below_0.99": 0, "argmax_off_label": 0} for a in arms}
    alone_dp: list[float] = []
    v3_probs: dict[str, list[float]] = {}
    for u in units:
        uid = str(u["unit"])
        it: dict[str, Any] = {
            "id": uid,
            "doc": str(u["doc"]),
            "lang": str(u["lang"]),
            "label": None,
            "group": u["group"],
            "w": float(u["w"]),
            "judge_S": u["judge_S"],
            "rec_p": float(u["recorded_p"]),
            "p": {},
            "p2": {},
            "choice3": None,
        }
        for sending, key2 in ((1, "p"), (2, "p2")):
            ans = (got.get((uid, sending, "main")) or {}).get("answers") or {}
            for a in arms:
                if a in ans:
                    it[key2][a] = rule.p_supported(a, ans[a])
                    if sending == 1:
                        diag[a]["label_mass_below_0.99"] += (ans[a].get("label_mass") or 1.0) < 0.99
                        diag[a]["argmax_off_label"] += ans[a].get("argmax_is_label") is False
            if sending == 1 and "V3" in ans:
                it["choice3"] = ans["V3"].get("choice")
                for opt, pv in (ans["V3"].get("probabilities") or {}).items():
                    v3_probs.setdefault(opt, []).append(float(pv))
        solo = (got.get((uid, 1, "v0_alone")) or {}).get("answers") or {}
        if "V0" in solo and it["p"].get("V0") is not None:
            alone_dp.append(abs(float(solo["V0"]["p_yes"]) - it["p"]["V0"]))
        items.append(it)
    legs = driver.read_lines(out / "legs.jsonl") if (out / "legs.jsonl").exists() else []
    cl = [ln for ln in legs if ln.get("event") == "close"]
    closed_ids = {ln.get("leg") for ln in cl}
    ids = [ln.get("identity_start") for ln in cl] + [ln.get("identity_end") for ln in cl]
    stamp: dict[str, dict[str, int]] = plan["state_match"]
    yields = {lg: c["rows"] / c["staged"] for lg, c in sorted(stamp.items()) if c["staged"]}
    ok_langs = {lg for lg, y in yields.items() if y >= rule.MIN_STATE_MATCH}
    live = [it for it in items if it["lang"] in ok_langs]
    full = [it for it in live if all(it["p"].get(a) is not None for a in arms)]
    twice = [it for it in full if all(it["p2"].get(a) is not None for a in arms)]
    g = rule.guard_figures(full)
    means = {
        a: round(sum(v) / len(v), 4) if v else None
        for a in arms
        for v in [[it["p"][a] for it in full]]
    }
    # EVAL.34 (owner R-146-32; review m2 of DESIGN-DPOL): legs move only when the MODEL (root and settings) moved;
    # an engine-build move is report-only, its builds named in the run record
    read_ids = [i for i in ids if i is not None]
    moved = any(not decide_same_model(read_ids[0], i) for i in read_ids[1:])
    builds = sorted(
        {str(i[k]) for i in read_ids for k in DECIDE_PIN_BUILD_FIELDS if i.get(k) is not None}
    )
    run = {
        "plane": str(
            plan.get("plane")
        ),  # "live" only for legs sent by `run` through the gateway (EVAL.25)
        "scope": "smoke leg only" if smoke_only else "all units",
        # the bound bytes of this reading, printed so that a tag's bindings can be checked on the output
        "units_sha256": plan["units_sha256"],
        "question_sha256": plan["question_sha256"],
        # a close line with no open line is a serve refused at the start of a leg: VOID, not an open leg
        "leg_open": any(
            ln.get("event") == "open" and ln.get("leg") not in closed_ids for ln in legs
        ),
        "pin_read_both_ends": bool(cl) and all(i is not None for i in ids),
        "pin_moved": any(ln.get("void") for ln in cl) or moved,
        # EVAL.34: the builds the legs saw, named — added only when there is more than one (a single-build run's
        # record keeps its bytes)
        **({"engine_builds": builds} if len(builds) > 1 else {}),
        "state_match_yield": {lg: round(y, 4) for lg, y in yields.items()},
        "languages_under_state_floor": sorted(set(yields) - ok_langs),
        "answered_share": len(full) / len(live) if live else 0.0,
        "guard_units_share": g["n"] / len(live) if live else 0.0,
        "sendings_identical": len(twice) >= 20 and all(it["p"] == it["p2"] for it in twice),
        # PREREG r2: the evidence the r2 rule reads beside the cache tell (an r1 rule ignores it)
        "sending_live_rate": sending_live_rate(legs, lines),
        "v0_label_agreement": g["label_agreement"] if g["label_agreement"] is not None else 0.0,
        "v0_mean_abs_dp": g["mean_abs_dp"] if g["mean_abs_dp"] is not None else 1.0,
        "counts": {
            "units_files_in_this_run_root": 1 + len(plan.get("extends", [])),
            "state_match_by_language": stamp,  # the kit's counts: staged, rows, not_state_matched, skipped
            "units_read": len(live),
            "answered_all_arms_sending_1": len(full),
            "answered_both_sendings": len(twice),
            "guard_units": g["n"],
            "legs_opened": sum(ln.get("event") == "open" for ln in legs),
            "legs_closed": len(cl),
            "v0_alone_units": len(alone_dp),
            "v0_alone_max_abs_dp_vs_packed": round(max(alone_dp), 6) if alone_dp else None,
            "diagnostics": diag,
            # content, for the smoke read: V2 is already turned round here, so a V2 read the wrong way shows as a
            # mean near one minus V1's; V3's four option probabilities as the serve returned them
            "mean_score_for_supported": means,
            "v3_mean_option_probabilities": {
                o: round(sum(v) / len(v), 4) for o, v in sorted(v3_probs.items())
            },
        },
    }
    return full, run


def _ended(raw: Any) -> dict[str, str]:
    """language -> reason class, from the stamp's ended_without_labels. Exactly the contract's shape, or REFUSED."""
    if not isinstance(raw, list):
        raise Refused(
            f"the label stamp's {ENDED_FIELD} is not a list (it is required, and empty when there is none)"
        )
    out: dict[str, str] = {}
    for e in raw:
        ok = (
            isinstance(e, dict)
            and set(e) == set(ENDED_KEYS)
            and e["lang"] in FIRST_CLASS
            and e["reason"] in END_REASONS
            and isinstance(e["guards_missed"], list)
            and all(g in END_GUARDS for g in e["guards_missed"])
            and isinstance(e["gross_stop"], bool)
            and isinstance(e["decision"], str)
            and e["decision"] != ""
        )
        if not ok or e["lang"] in out:
            raise Refused(
                f"the label stamp's {ENDED_FIELD} has an entry that is not the contract's {ENDED_KEYS}"
            )
        out[e["lang"]] = e["reason"]
    if list(out) != [lg for lg in FIRST_CLASS if lg in out]:
        raise Refused(f"the label stamp's {ENDED_FIELD} is not in the order {FIRST_CLASS}")
    return out


def read_labels(
    path: Path, stamp_path: Path
) -> tuple[dict[str, tuple[str, str]], set[str], set[str], dict[str, str]]:
    """(unit -> (language, resolved label), the languages with a stop record, those still open, those the judge
    check ended without labels -> reason class) from the judge kit's TRIAL label file and its stamp (PREREG 3.12 of
    that check: the only label path the trial reads). REFUSED unless the stamp names that file and its sha256, its
    three language sets are of the contract's shape, disjoint and cover the four languages, and every row has
    exactly the keys unit, lang, resolved, a string id, a label of the closed set and a stopped language, in the
    number the stamp gives for that language. A file with no row is the contract's too (languages ended, none
    stopped). A per-language label file of that check has other keys and another sha256: it is refused, so no label
    of a language is read before its stop."""
    doc = _json(stamp_path, "label stamp")
    if doc.get("file") != TRIAL_LABEL_FILE or tuple(doc.get("keys") or ()) != TRIAL_LABEL_KEYS:
        raise Refused(f"the label stamp is not the stamp of {TRIAL_LABEL_FILE}")
    try:
        got = sha256_file(path)
    except OSError as exc:
        raise Refused(f"the label file {Path(path).name} is not readable") from exc
    if doc.get("sha256") != got:
        raise Refused(
            f"the label file is not the one its stamp names (sha256): only {TRIAL_LABEL_FILE} is read"
        )
    ended = _ended(doc.get(ENDED_FIELD))
    held, open_ = doc.get(STOPPED_FIELD), doc.get(OPEN_FIELD)
    if not isinstance(held, dict) or not isinstance(open_, list) or len(set(open_)) != len(open_):
        raise Refused(f"the label stamp has no {STOPPED_FIELD} mapping or no {OPEN_FIELD} list")
    stopped, waiting = set(held), set(open_)
    disjoint = len(stopped) + len(waiting) + len(ended) == len(stopped | waiting | set(ended))
    if not disjoint or stopped | waiting | set(ended) != set(FIRST_CLASS):
        raise Refused(
            "the label stamp's stopped, ended and open languages are not disjoint or do not cover the four"
        )
    labels: dict[str, tuple[str, str]] = {}
    per_language = dict.fromkeys(stopped, 0)
    for n, line in enumerate(jsonl_lines(Path(path).read_text(encoding="utf-8")), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        ok = tuple(row) == TRIAL_LABEL_KEYS and isinstance(row["unit"], str) and row["unit"] != ""
        if not ok or row["resolved"] not in LABELS:
            raise Refused(
                f"label file line {n}: needs exactly the keys {TRIAL_LABEL_KEYS}, a string id and 'resolved' in {LABELS}"
            )
        if row["lang"] not in stopped:
            raise Refused(f"label file line {n}: a label of a language with no stop record")
        if row["unit"] in labels:
            raise Refused(f"label file line {n}: a unit labelled twice")
        labels[row["unit"]] = (str(row["lang"]), str(row["resolved"]))
        per_language[row["lang"]] += 1
    stamped = {lg: c.get("rows") if isinstance(c, dict) else None for lg, c in held.items()}
    if len(labels) != doc.get("rows") or per_language != stamped:
        raise Refused(
            "the label stamp names another row count than the label file has (in all, or for a language)"
        )
    return labels, stopped, waiting, ended


def score_run(
    run_root: Path,
    units_path: Path,
    rule: ModuleType,
    labels_path: Path,
    labels_stamp: Path,
    label_states: dict[str, str],
    reps: int,
) -> dict[str, Any]:
    """The instrument state and, only when it is PASS, the figures. The guard is evaluated before any label is read;
    a label is joined only for a language that HAS A STOP RECORD in the judge check and whose label state is PASS,
    and only when the run root's units file reaches that language's last staging (no reading on a prefix)."""
    missing = sorted(set(FIRST_CLASS) - set(label_states))
    wrong = sorted(
        lg for lg, st in label_states.items() if st not in LABEL_STATES or lg not in FIRST_CLASS
    )
    if missing or wrong:
        raise Refused(
            f"--label-state must name every first-class language with one of {LABEL_STATES}: "
            f"missing {missing}, wrong {wrong}"
        )
    items, run = read_run(run_root, units_path, rule)
    state, cause = rule.guard_state(run)
    doc: dict[str, Any] = {
        "plane": run["plane"],
        "guard_state": state,
        "guard_cause": cause,
        "run": run,
    }
    if state != "PASS":
        return {**doc, "instrument_state": state, "cause": cause}
    labels: dict[str, tuple[str, str]] = {}
    ended: dict[str, str] = {}
    # With every language OPEN the kit has written no label file and no stamp, and none is read. Whenever a stamp
    # exists, or a language is given as stopped, the typed states are checked against it (OPEN too).
    if any(st != "OPEN" for st in label_states.values()) or Path(labels_stamp).exists():
        labels, stopped, waiting, ended = read_labels(labels_path, labels_stamp)
        doc["labels_sha256"] = sha256_file(labels_path)
        typed = label_states.items()
        early = sorted(lg for lg, st in typed if st == "PASS" and lg not in stopped)
        unfounded = sorted(
            lg for lg, st in typed if st == "FAIL" and lg not in stopped and lg not in ended
        )
        late = sorted(lg for lg, st in typed if st == "OPEN" and lg not in waiting)
        if early or unfounded or late:
            raise Refused(
                f"the label states do not agree with the kit's stamp: given as PASS without a stop record {early}, "
                f"given as FAIL with neither a stop record nor an ended-without-labels entry {unfounded}, "
                f"given as OPEN with a stop record or an ended-without-labels entry {late}"
            )
    joinable = {lg for lg, st in label_states.items() if st == "PASS"}
    # NO READING ON A PREFIX: a labelled unit of a joined language that is not in the units file can only be one the
    # kit left out as not state-matched (it labels every staged unit, and writes the matched ones to the units
    # file). More of them than the units stamp counts means the run root was not continued to the units file of
    # that language's last staging.
    in_file = {str(u["unit"]) for u in load_units(units_path, "trial")[0]}
    unmatched = {
        lg: c["not_state_matched"] for lg, c in run["counts"]["state_match_by_language"].items()
    }
    outside = dict.fromkeys(sorted(joinable), 0)
    for uid, (lg, _label) in labels.items():
        if lg in joinable and uid not in in_file:
            outside[lg] += 1
    prefix = sorted(lg for lg, n in outside.items() if n > unmatched.get(lg, 0))
    if prefix:
        raise Refused(
            f"labelled units of {prefix} have no unit in this run root's units file, more than its stamp counts as "
            f"unmatched ({ {lg: (outside[lg], unmatched.get(lg, 0)) for lg in prefix} }): continue the run root "
            "with the units file of that language's last staging (no reading on a prefix)"
        )
    n_not: dict[str, int] = {}
    joined: dict[str, int] = {}
    for it in items:
        if it["lang"] not in joinable:
            continue  # no label of a language that has not stopped (or whose labels were refused) is joined
        lang, label = labels.get(it["id"], (it["lang"], None))
        if lang != it["lang"]:
            raise Refused(
                "a label's language is not its unit's language: the label file is not these units'"
            )
        it["label"] = label
        joined[it["lang"]] = joined.get(it["lang"], 0) + (label is not None)
        if rule.cls(it) == 0:
            n_not[it["lang"]] = n_not.get(it["lang"], 0) + 1
    unjoined = sorted(lg for lg in joinable & {it["lang"] for it in items} if not joined.get(lg))
    if unjoined:
        raise Refused(
            f"no scored unit of {unjoined} found a label: the label file's units do not join the units file's"
        )
    run["label_states"], run["n_label_notS"] = label_states, n_not
    state, cause, kept = rule.instrument_state(run)

    def left_out(lg: str) -> str:
        if lg in ended:
            return f"ended without labels in the judge check ({ended[lg]})"
        if label_states[lg] != "PASS":
            return f"label state {label_states[lg]}"
        return (
            "state match under the floor"
            if lg in run["languages_under_state_floor"]
            else "no unit staged"
        )

    doc.update(
        instrument_state=state,
        cause=cause,
        languages_kept=kept,
        languages_left_out={lg: left_out(lg) for lg in sorted(label_states) if lg not in kept},
        # the pooled figures are the reading of record only once no language is still being labelled: every
        # language has stopped, or was ended without labels by the judge check
        pooled_is_of_record=all(st != "OPEN" for st in label_states.values()),
        scored_units_with_a_label=sum(joined.values()),
        scored_units_with_a_label_by_language=dict(sorted(joined.items())),
        labelled_units_not_in_the_units_file_by_language=outside,
        labelled_not_supported_by_language=n_not,
    )
    if state == "PASS":
        doc["figures"] = rule.score(items, kept, reps)
    return doc


# ------------------------------------------------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "guard", "score", "answers"):
        p = sub.add_parser(name)
        p.add_argument("--units", required=True)
        p.add_argument("--run-root", required=True)
        if name == "run":
            p.add_argument("--mode", required=True, choices=MODES)
            p.add_argument("--units-counts")
            p.add_argument("--variants")
            p.add_argument("--variants-sha256")
            p.add_argument("--expect-v0-sha256", required=True)
            p.add_argument("--expect-pin-digest", required=True)
            p.add_argument("--width", type=int)
            p.add_argument("--smoke", type=int, default=0)
            p.add_argument("--repeat-share", type=float, default=0.2)
            p.add_argument("--until", choices=UNTIL, default="end")
            p.add_argument("--call-cap", type=int)
            p.add_argument("--site", choices=SITES, default="support")
        if name in ("guard", "score"):
            p.add_argument("--rule", required=True)
            p.add_argument("--rule-sha256", required=True)
        if name == "guard":
            p.add_argument("--smoke-only", action="store_true")
        if name == "score":
            p.add_argument("--labels", required=True)
            p.add_argument("--labels-counts", required=True)
            p.add_argument("--label-state", action="append", default=[])
            p.add_argument("--reps", type=int, default=2000)
        if name in ("score", "answers"):
            p.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    units, run_root = Path(a.units).resolve(), Path(a.run_root).resolve()
    try:
        if a.cmd == "run":
            return _cmd_run(a, units, run_root)
        if a.cmd == "answers":
            lines = driver.read_lines(_out(run_root) / "results.jsonl")
            first = {
                ln["unit"]: ln
                for ln in lines
                if ln["sending"] == 1 and ln["kind"] == "main" and "answers" in ln
            }
            again = {ln["unit"]: ln for ln in lines if ln["sending"] == 2 and "answers" in ln}
            with Path(a.out).resolve().open("w", encoding="utf-8") as fh:
                for uid, ln in sorted(first.items()):
                    p_yes = ln["answers"]["V0"]["p_yes"]
                    rp = again[uid]["answers"]["V0"]["p_yes"] if uid in again else None
                    row = {
                        "unit": uid,
                        "p": p_yes,
                        "answer": "yes" if p_yes >= 0.5 else "no",
                        "repeat_p": rp,
                    }
                    fh.write(json.dumps(row, sort_keys=True) + "\n")
            print(f"answers: {len(first)} units, {len(again)} with a repeat")
            return 0
        rule = load_pinned(Path(a.rule).resolve(), a.rule_sha256, "d3prompt_rule")
        if a.cmd == "guard":
            _items, run = read_run(run_root, units, rule, smoke_only=a.smoke_only)
            state, cause = rule.guard_state(run)
            out = {"guard_state": state, "cause": cause, "rule_sha256": a.rule_sha256, **run}
            print(json.dumps(out, sort_keys=True, indent=1))
            return 0
        states = dict(s.split("=", 1) for s in a.label_state)
        labels, stamp = Path(a.labels).resolve(), Path(a.labels_counts).resolve()
        doc = score_run(run_root, units, rule, labels, stamp, states, a.reps)
        doc["rule_sha256"] = a.rule_sha256
        Path(a.out).resolve().write_text(
            json.dumps(doc, sort_keys=True, indent=1) + "\n", encoding="utf-8"
        )
        print(
            f"score: plane {doc['plane']} instrument state {doc['instrument_state']} {doc.get('cause', '')}"
        )
        return 0
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return EXIT_REFUSED


def check_expected_pin(expected: str, configured: str) -> None:
    """EVAL.34 (owner R-146-32; DESIGN-DPOL B3): REFUSED unless the configured MODEL digest (``decide_pin_digest`` of
    km.toml's [decide.pin]: root and settings) is the model of ``--expect-pin-digest``. An old FULL-pin digest of the
    same model (km.common.config.DECIDE_LEGACY_PINS) is accepted; another model's digest is refused."""
    from km.common.config import decide_pin_canon

    if decide_pin_canon(expected)[0] != configured:
        raise Refused(
            f"the configured decide pin digest {configured} is not the model of the expected {expected}"
        )


def _cmd_run(a: argparse.Namespace, units: Path, run_root: Path) -> int:
    from d3trials.bind import real_plane
    from km.common.config import decide_pin, decide_pin_digest, load_config

    cfg = load_config()
    digest = decide_pin_digest(decide_pin(cfg))
    check_expected_pin(a.expect_pin_digest, digest)
    variants = None
    if a.mode == "trial":
        if not a.variants or not a.variants_sha256:
            raise Refused("mode trial needs --variants and --variants-sha256")
        variants = load_pinned(Path(a.variants).resolve(), a.variants_sha256, "d3prompt_variants")
    print(
        f"supportq run: LIVE plane (gateway, km-decide), mode {a.mode}, until {a.until}, pin digest {digest}"
    )
    try:
        leg = run_leg(
            real_plane(cfg, purpose=f"d3-supportq-{a.mode}"),
            run_root,
            units,
            a.mode,
            units_stamp=Path(a.units_counts).resolve() if a.units_counts else None,
            variants=variants,
            expect_v0_sha256=a.expect_v0_sha256,
            requested_width=a.width,
            smoke=a.smoke,
            repeat_share=a.repeat_share,
            until=a.until,
            call_cap=a.call_cap,
            plane_kind="live",
            site=a.site,
        )
    except driver.LegVoid as exc:
        print(f"VOID: {exc}", file=sys.stderr)
        return EXIT_VOID
    except (driver.PlaneDown, KeyboardInterrupt) as exc:
        print(f"INTERRUPTED: {type(exc).__name__}: resume with the same command", file=sys.stderr)
        return EXIT_INTERRUPTED
    keys = ("leg", "to_send", "answered", "width", "identity_start", "identity_end")
    print(json.dumps({k: leg[k] for k in keys}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
