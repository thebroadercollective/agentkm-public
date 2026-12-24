"""Codesplit Row 4 (session 130, lane CSBUILD; PLAN eval/reports/session-130/card3/PLAN-r5.txt Row 4 / 4e): ONE capture LEG on
the clone ``km_codesplit`` with an arm store swapped in (eval/tools/cs3_arms.py), through rp_capture with the ``CS`` arm (the
shipped retrieval config, every redesign lever pinned — eval/tools/rp_arms_cs.py) and the FROZEN keyword terms (4d).

RETRIEVAL STACK ONLY: [system].phase must resolve ``retrieval`` (rp_capture embeds the question through the phase-resolved
retrieval aliases and reranks through km-rerank). The model plane is reached ONLY by rp_capture: the cache-busting client is
asserted there (OI-57), the fan-out width is ``resolve_fanout_width`` over the three aliases and is logged with the peak
in-flight rerank count (OI-390, the RETRIEVAL-phase rule: the dispatcher runs observe-only, so the driver bounds itself).

Every refusal below happens BEFORE the first plane call (exit 3, nothing captured):
  * the item-audit gate: a PASS record of THESE pack bytes (item_audit_row3.require_pass);
  * the PREREG-A tag exists and is ANNOTATED (``git cat-file -t`` = tag) — waived only for ``--rehearse`` (4e precedes 4f);
  * [system].phase resolves retrieval; CS pins km.toml's shipped redesign subtree exactly (rp_arms_cs.shipped_mismatch);
  * the clone's swap state names THIS leg's store and its live checksum still equals the recorded one;
  * the meter: the calls already spent + 3 x the leg's questions <= the row's HARD STOP (PLAN-r5 section 5: Row 4 =
    captures + slice 21,735; the 4e rehearsal is Row 3's, 7,350) — every request counts;
  * the serve identity (engine-reported, the full compared field set of km.common.serving) is readable on every alias and,
    after the run's first leg, EQUAL to the run's pin (serve-identity-pin.json): readings drawn across a serve change are not
    one measurement.
At the leg's END: the identity re-read (a moved compared field or an unreadable read VOIDS the leg — exit 5, the controller
stops the run); the store re-checked (a moved store VOIDS too); ``gpu_memory_utilization`` and every other serve_extra field
are printed REPORT-ONLY (owner R-122-23); the gateway LEDGER's attempt-level outcomes per engine for THIS pid
(eval/tools/ledger_outage.py, OI-650, LANE-RULES 18) are printed REPORT-ONLY; the meter is settled with the leg's real calls
(two query embeds + one rerank per question, rp_capture's own counts).
FLAGS (lane CSFLAG, PREREG-A B16): rp_capture runs with ``--allow-flagged`` and the report's ``flagged`` map is RE-READ: a
flag outside the closed allow-list FALL_OPEN_FLAGS (the production keyword fall-open on empty frozen terms), a malformed entry
or a missing map VOIDS the leg; the summary records the flagged count by class (counts only).
Outputs: <run-root>/local-only/legs/<leg>/{capture.jsonl, capture-report.json, queries.jsonl (rehearsal)} (question / document
paths: local-only, gitignored) and <run-root>/legs/<leg>/summary.json (COUNTS only). Exit 0 ok | 3 refused | 5 void.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

#: leg -> the store the clone must have swapped in (cs3_arms arm names)
LEG_STORE = {
    "AA": "AA",
    "AA_CAP": "AA",
    "AA_BLD": "AAp",
    "ON": "ON",
    "KW0": "KW0",
    "KW1": "KW1",
    "KW2": "KW2",
    "T128": "T128",
    "OFF": "OFF",
    "SLICE_AA": "AA",
    "SLICE_ON": "ON",
}
#: the roles the verdict reads (score_row3: AA, AA_CAP, AA_BLD, X = ON, KW0) — option B labels exactly these heads
VERDICT_LEGS = ("AA", "AA_CAP", "AA_BLD", "ON", "KW0")
#: PLAN-r5 row order of the legs of record
LEG_ORDER = (
    "AA",
    "AA_CAP",
    "AA_BLD",
    "ON",
    "KW0",
    "KW1",
    "KW2",
    "T128",
    "OFF",
    "SLICE_AA",
    "SLICE_ON",
)
CALLS_PER_QUESTION = (
    3  # two query embeds (rp_capture.py:682-683) + one rerank (rp_capture.py:736) with --arms CS
)
ROW4_HARD_STOP = 21735
ROW3_HARD_STOP = 7350
ARM = "CS"

#: lane CSFLAG (session 130; PREREG-A B16): the CLOSED allow-list of rp_capture question flags a leg of record may carry and
#: still settle. rp_capture exits 4 on ANY flag without ``--allow-flagged`` (rp_capture.py ``cmd_capture``); the frozen 4d
#: keyword terms are EMPTY for some questions, so the kw read hook (rp_arms_kw.py) records the production fall-open
#: ``keyword_llm_fallback:<list>:empty`` (km.retrieval.keyword_llm FALLBACK_EMPTY: a RECORDED fallback that is NOT a failure,
#: ``fail_detail``) on both of its production-path lists and the CS slot carries today's FTS arm, exactly as /ask does.
#: Every other class (a statement timeout or exception — a FAILURE in production too; an instrument shortfall; a missing or
#: flagged terms row; another plugin's flag; anything unknown) still VOIDS the leg. flag -> why it is allowed.
FALL_OPEN_FLAGS: dict[str, str] = {
    "keyword_llm_fallback:llmkx:empty": "the CS arm's own keyword slot (kw_llmkx): empty frozen terms -> today's FTS arm",
    "keyword_llm_fallback:llmk:empty": "the untranslated production-path list (not CS's slot), same empty frozen terms",
}


def flag_class(flag: str) -> str:
    """A flag's CLASS for the ledger line: its text up to the last ':' for a counted shape (``knear_short:12`` ->
    ``knear_short``), the whole string otherwise. Classes carry no question id and no term text."""
    head, sep, tail = str(flag).rpartition(":")
    return head if sep and tail.isdigit() else str(flag)


def split_flags(flagged: Any) -> dict[str, Any]:
    """The report's ``flagged`` map (qid -> [flag, ...]) split against FALL_OPEN_FLAGS: COUNTS by class only.
    ``bad`` is True on any flag outside the allow-list, an empty flag list recorded as flagged, or a malformed map."""
    if not isinstance(flagged, Mapping):
        return {"questions": 0, "allowed": {}, "not_allowed": {}, "malformed": 1, "bad": True}
    allowed: dict[str, int] = {}
    other: dict[str, int] = {}
    malformed = 0
    for flags in flagged.values():
        if not isinstance(flags, list) or not flags:
            malformed += 1
            continue
        for f in flags:
            ok = isinstance(f, str) and f in FALL_OPEN_FLAGS
            key = flag_class(f) if isinstance(f, str) else "<non-string flag>"
            bucket = allowed if ok else other
            bucket[key] = bucket.get(key, 0) + 1
    return {
        "questions": len(flagged),
        "allowed": dict(sorted(allowed.items())),
        "not_allowed": dict(sorted(other.items())),
        "malformed": malformed,
        "bad": bool(other) or malformed > 0,
    }


class LegRefused(RuntimeError):
    """A pre-condition does not hold; no plane call was made."""


def meter_spent(path: Path) -> int:
    if not Path(path).is_file():
        return 0
    return sum(
        int(json.loads(ln).get("calls", 0))
        for ln in Path(path).read_text().splitlines()
        if ln.strip()
    )


def meter_add(path: Path, row: Mapping[str, Any]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with Path(path).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(row), sort_keys=True) + "\n")


def compared_fields() -> tuple[str, ...]:
    from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS

    return tuple(SERVE_IDENTITY_COMPARED_FIELDS)


def identity_moved(
    before: Mapping[str, Any], after: Mapping[str, Any], aliases: list[str]
) -> dict[str, list[str]]:
    """alias -> the moved compared fields; an absent / unreadable read on either side counts as MOVED (conservative)."""
    out: dict[str, list[str]] = {}
    for a in aliases:
        b, e = before.get(a), after.get(a)
        if (
            not b
            or not e
            or b.get("unread_fields")
            or e.get("unread_fields")
            or not b.get("root")
            or not e.get("root")
        ):
            out[a] = ["unread"]
            continue
        diff = [f for f in compared_fields() if b.get(f) != e.get(f)]
        if diff:
            out[a] = diff
    return out


def live_identity_reader(alias: str) -> dict | None:
    """Engine-reported serve identity resolved THROUGH the gateway's route table (km.common.serving)."""
    from km.common.serving import engine_serve_identity

    return engine_serve_identity(
        alias, base_url=os.environ.get("KM_LLM_BASE_URL"), api_key=os.environ.get("KM_LLM_API_KEY")
    )


def git_tag_type(tag: str) -> str | None:
    root = Path(__file__).resolve().parents[2]
    got = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-t", tag], capture_output=True, text=True, check=False
    )
    return got.stdout.strip() if got.returncode == 0 else None


def live_state_reader(expect_db: str) -> Callable[[], dict[str, Any]]:
    def read() -> dict[str, Any]:
        import cs3_arms as A

        from km.common.config import driver_dsn
        from km.common.db import get_engine

        driver_dsn(allow_production=False)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        with get_engine().connect() as conn:
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
            A.assert_db(conn, expect_db)
            st = A.read_state(conn)
            now, _n = A.live_checksum(conn, st["affected"])
            conn.rollback()
        return {"arm": st["arm"], "live_checksum": st["live_checksum"], "live_checksum_now": now}

    return read


def live_ledger(t0: float, t1: float) -> dict[str, Any]:
    from km.common import gateway_ledger

    if not gateway_ledger.enabled():
        return {"lines": ["LEDGER REPORT-ONLY skipped: the gateway ledger is OFF in this process"]}
    import ledger_outage as lo

    gateway_ledger.flush()
    return lo.leg_report(gateway_ledger.ledger_dir(), since=t0, until=t1, pids=[os.getpid()])


def live_capture(argv: list[str]) -> int:
    import rp_capture

    return int(rp_capture.main(argv))


def _aliases(toml: Mapping[str, Any]) -> list[str]:
    from km.common.config import embed_text_model, embed_visual_model

    return [embed_text_model(dict(toml)), embed_visual_model(dict(toml)), "km-rerank"]


def _store_ok(st: Mapping[str, Any], want: str) -> str | None:
    if st.get("arm") != want:
        return f"the clone's swapped store is {st.get('arm')!r}, not this leg's {want!r} (run cs3_arms swap first)"
    if st.get("live_checksum_now") != st.get("live_checksum"):
        return "the affected set's live checksum differs from the one the swap recorded"
    return None


def read_capture_report(path: Path) -> tuple[dict[str, Any], str | None]:
    """``(report, problem)`` for rp_capture's ``--report`` file (OI-659). ``problem`` is None only for a file that exists
    and parses to a NON-EMPTY JSON object; otherwise ``report`` is ``{}`` and ``problem`` names why (missing /
    unparseable / not a JSON object / empty). Never raises: a bad report is a VOID leg, never a crash before the meter."""
    if not path.is_file():
        return {}, f"is missing ({path.name})"
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return {}, f"is unparseable ({type(exc).__name__})"
    if not isinstance(body, dict):
        return {}, f"is not a JSON object ({type(body).__name__})"
    if not body:
        return {}, "is empty"
    return body, None


def run_leg(
    *,
    leg: str,
    queries: Path,
    kwterms: Path,
    manifest: Path,
    run_root: Path,
    expect_db: str,
    pack: Path,
    audit_record: Path,
    prereg_tag: str | None,
    meter: Path,
    hard_stop: int,
    rehearse: bool,
    fanout_k: int | None,
    toml: Mapping[str, Any],
    capture_fn: Callable[[list[str]], int] = live_capture,
    identity_reader: Callable[[str], dict | None] = live_identity_reader,
    state_reader: Callable[[], dict[str, Any]] | None = None,
    tag_reader: Callable[[str], str | None] = git_tag_type,
    ledger_fn: Callable[[float, float], Mapping[str, Any]] = live_ledger,
) -> dict[str, Any]:
    import item_audit_row3 as IA
    import rp_arms_cs

    from km.common.config import system_phase

    if leg not in LEG_STORE:
        raise LegRefused(f"leg {leg!r} not in {sorted(LEG_STORE)}")
    state_reader = state_reader or live_state_reader(expect_db)
    try:
        IA.require_pass(Path(audit_record), Path(pack))
    except IA.AuditRefused as exc:
        raise LegRefused(f"item-audit gate: {exc}") from exc
    if not rehearse:
        if not prereg_tag or tag_reader(prereg_tag) != "tag":
            raise LegRefused(
                f"PREREG-A tag {prereg_tag!r} is absent or not annotated: no capture of record before it"
            )
    phase = system_phase(dict(toml))
    if phase != "retrieval":
        raise LegRefused(
            f"[system].phase resolves {phase!r}: the captures run on the RETRIEVAL stack"
        )
    mism = rp_arms_cs.shipped_mismatch(toml)
    if mism:
        raise LegRefused(f"CS is not the shipped configuration: {mism}")
    bad = _store_ok(state_reader(), LEG_STORE[leg])
    if bad:
        raise LegRefused(f"store: {bad}")
    rows = [ln for ln in Path(queries).read_text(encoding="utf-8").splitlines() if ln.strip()]
    lo = Path(run_root) / "local-only" / "legs" / leg
    lo.mkdir(parents=True, exist_ok=True)
    qpath = Path(queries)
    if rehearse:
        rows = rows[:1]
        qpath = lo / "queries.jsonl"
        qpath.write_text(rows[0] + "\n", encoding="utf-8")
    spent = meter_spent(meter)
    projected = CALLS_PER_QUESTION * len(rows)
    if spent + projected > hard_stop:
        raise LegRefused(
            f"hard stop: {spent} spent + {projected} projected > {hard_stop} — no call made"
        )
    aliases = _aliases(toml)
    start = {a: identity_reader(a) for a in aliases}
    unread = [a for a, r in start.items() if not r or r.get("unread_fields") or not r.get("root")]
    if unread:
        raise LegRefused(f"serve identity unreadable at leg start for {unread}")
    pin_path = Path(run_root) / "serve-identity-pin.json"
    if pin_path.is_file():
        pinned = json.loads(pin_path.read_text(encoding="utf-8"))
        moved = identity_moved(pinned, start, aliases)
        if moved:
            raise LegRefused(
                f"the serve changed since the run's first leg: {moved} — not one measurement"
            )
    else:
        pin_path.parent.mkdir(parents=True, exist_ok=True)
        pin_path.write_text(json.dumps(start, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    out, rep = lo / "capture.jsonl", lo / "capture-report.json"
    argv = ["capture", "--queries", str(qpath), "--manifest", str(manifest), "--out", str(out), "--report", str(rep),
            "--expect-db", expect_db, "--arm-input", f"kwterms={kwterms}", "--arms", ARM,
            "--allow-flagged"]  # fmt: skip
    # --allow-flagged lets rp_capture FINISH on a flagged question; it never widens what settles: the report's `flagged`
    # map is re-read below and any flag outside FALL_OPEN_FLAGS (or a missing map) VOIDS the leg (lane CSFLAG, B16)
    if fanout_k:
        argv += ["--fanout-k", str(int(fanout_k))]
    t0 = time.time()
    try:
        rc = capture_fn(argv)
    except Exception as exc:  # noqa: BLE001 - a crashed capture is metered (projection) and VOIDS the leg
        rc = 99
        print(
            f"rp_capture raised {type(exc).__name__}: the leg is metered at its projection and VOID",
            file=sys.stderr,
        )
    t1 = time.time()
    end = {a: identity_reader(a) for a in aliases}
    moved = identity_moved(start, end, aliases)
    st_end = state_reader()
    store_bad = _store_ok(st_end, LEG_STORE[leg])
    report, report_problem = read_capture_report(rep)
    # Fable csbuild r1 MINOR-2: rp_capture writes its report only at its END — a crashed leg (rc != 0 or no report) meters
    # its PROJECTION, never 0: every request counts, and the next leg's pre-check reads this row. OI-659: rc 0 alone never
    # settles — the report FILE must exist and parse to a non-empty JSON object, else the leg is unsettled AND VOID.
    settled = rc == 0 and report_problem is None
    calls = (
        int(report.get("rerank_calls", 0)) + 2 * int(report.get("questions", 0))
        if settled
        else projected
    )
    meter_add(
        meter,
        {
            "step": f"row4 leg {leg}{' rehearsal' if rehearse else ''}"
            + ("" if settled else " UNSETTLED (projected)"),
            "calls": calls,
            "utc": round(t1, 1),
        },
    )
    ledger = ledger_fn(t0, t1)
    if settled and "flagged" in report:
        flags = split_flags(report["flagged"])
    else:  # a settled report without the map is unknown -> VOID; an unsettled leg already VOIDS on its rc
        flags = {
            "questions": None,
            "allowed": {},
            "not_allowed": {},
            "malformed": 0,
            "bad": settled,
        }
    void_reason = None
    if moved:
        void_reason = f"serve identity moved inside the leg: {moved}"
    elif store_bad:
        void_reason = f"store moved inside the leg: {store_bad}"
    elif rc != 0:
        void_reason = f"rp_capture exited {rc}"
    elif report_problem is not None:
        void_reason = f"rp_capture exited 0 but its capture report {report_problem} (OI-659)"
    elif flags["bad"]:
        void_reason = (
            "the capture report carries no `flagged` map"
            if flags["questions"] is None
            else f"flags outside the fall-open allow-list: {flags['not_allowed']}"
            f" (malformed entries {flags['malformed']})"
        )
    summary = {
        "leg": leg,
        "store": LEG_STORE[leg],
        "rehearsal": bool(rehearse),
        "questions": int(report.get("questions", 0)) if settled else len(rows),
        "settled": settled,
        "calls": calls,
        "meter_after": meter_spent(meter),
        "hard_stop": hard_stop,
        "fanout": report.get("fanout"),
        "rp_capture_rc": rc,
        # COUNTS by class only (no qid): the fall-opens a contrast keeps or excludes are NAMED (D-IMPL-322 D-10, B16)
        "flagged_questions": flags["questions"],
        "flags_allowed": flags["allowed"],
        "flags_not_allowed": flags["not_allowed"],
        "void": void_reason is not None,
        "void_reason": void_reason,
        "identity_report_only": {a: (end.get(a) or {}).get("serve_extra") for a in aliases},
        "ledger_outage": list(ledger.get("lines", [])),
        "capture_path": str(out),
        "capture_sha256": IA.sha256_file(out) if out.is_file() else None,
        "seconds": round(t1 - t0, 1),
    }
    sd = Path(run_root) / "legs" / leg
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--leg", required=True, choices=sorted(LEG_STORE))
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--kwterms", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--expect-db", default="km_codesplit")
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--audit-record", type=Path, required=True)
    ap.add_argument("--prereg-tag", default=None)
    ap.add_argument("--meter", type=Path, required=True)
    ap.add_argument("--hard-stop", type=int, default=ROW4_HARD_STOP)
    ap.add_argument("--rehearse", action="store_true")
    ap.add_argument("--fanout-k", type=int, default=None)
    a = ap.parse_args(argv)
    from km.common.config import load_config

    try:
        s = run_leg(
            leg=a.leg, queries=a.queries, kwterms=a.kwterms, manifest=a.manifest, run_root=a.run_root,
            expect_db=a.expect_db, pack=a.pack, audit_record=a.audit_record, prereg_tag=a.prereg_tag, meter=a.meter,
            hard_stop=a.hard_stop, rehearse=a.rehearse, fanout_k=a.fanout_k, toml=load_config().toml,
        )  # fmt: skip
    except LegRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3
    print(
        json.dumps(
            {
                k: s[k]
                for k in (
                    "leg",
                    "store",
                    "questions",
                    "calls",
                    "meter_after",
                    "void",
                    "void_reason",
                    "flagged_questions",
                    "flags_allowed",
                    "flags_not_allowed",
                )
            }
        )
    )
    return 5 if s["void"] else 0


if __name__ == "__main__":
    sys.exit(main())
