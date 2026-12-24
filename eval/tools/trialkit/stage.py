"""STAGING of the three seats (card 2.4, 2.8): opaque units -> shards of at most SHARD_BUDGET measured bytes (render +
prompt + rubric; LANE.14, R-136-69, gradekit.shard_budget), one prompt FILE a shard (LANE.05), one round_audit manifest
a shard (one audit pass a shard, so a re-dispatch re-marks one shard only; LANE.04).

  <run>/local-only/stage/<wave>/<shard>.render.jsonl   what the agent reads (text)
  <run>/local-only/stage/<wave>/<shard>.prompt.txt     its whole instruction (the dispatch names THIS path)
  <run>/local-only/stage/<wave>/out/<shard>.jsonl      the agent's output
  <run>/local-only/manifests/<shard>.json              round_audit's manifest (prompt, render, rubric, output, type)
  <run>/local-only/registry/<wave>.json                unit ids a shard and every unit's context (text)
  <run>/stage/<wave>.json                              counts, bytes and sha256 of every shard (no text, no id)

The transcript audit is scripts/fa/gold/round_audit.py (its server-tool rule refuses an advisor call, OI-970), reached
through oi791s1.stagekit's pinned loader. Units never carry an arm, a store id or another seat's record: the SECOND unit
holds nothing of AUTHOR's checklist (tested), the RECONCILE unit refers to facts by ref and shows each quote's window."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from gradekit import shard_budget as SB

from . import const as C
from .util import Refused, dump_jsonl, excl_write, hkey, local_only, sha_file, sha_text

KIT_DIR = Path(__file__).resolve().parent
KIT_AGENTS = KIT_DIR / "agents"
SEATS: dict[str, tuple[str, str]] = {
    "author": ("trial-author-opus", "rubrics/author-v1.md"),
    "second": ("trial-second-author-opus", "rubrics/second-v1.md"),
    "reconcile": ("trial-reconcile-opus", "rubrics/reconcile-v1.md"),
}
#: every definition a round of this kit dispatches: the staged seats and the grader (its waves are not staged here)
CHECKED_TYPES: tuple[str, ...] = (*(v[0] for v in SEATS.values()), "trial-grader-opus")
AGENT_MODEL = "claude-opus-5-6"  # LANE.16
AGENT_EFFORT = (
    "high"  # LANE.16: without it a rater runs at the controller session's effort (R-147-304)
)


def rubric_path(seat: str) -> Path:
    return KIT_DIR / SEATS[seat][1]


def kit_sha() -> str:
    """One sha256 over the kit's own files (name and bytes)."""
    import hashlib

    h = hashlib.sha256()
    for p in sorted(KIT_DIR.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(p.relative_to(KIT_DIR).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def seed_id(seed_key: str) -> str:
    """The OPAQUE id an AUTHOR sees (no chunk, document or class)."""
    return "seed-" + hkey("trial-t-seed", seed_key)[:12]


def item_id(seed_key: str) -> str:
    """The question's item id (capture list, pack, SECOND and RECONCILE units): no ``|`` (lane A's unit separator)."""
    return "trial-" + hkey(C.ITEM_SALT, seed_key)[:12]


# ------------------------------------------------------------------------------------------------ units
def author_unit(seed: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "seed_id": seed_id(str(seed["seed_key"])),
        "class": seed["class"],
        "question_language": "en",
        "passages": [
            {k: p.get(k) for k in ("passage_id", "family", "language", "title", "text")}
            for p in seed["passages"]
        ],
    }


def second_unit(
    rec: Mapping[str, Any], seed: Mapping[str, Any], pool: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The SECOND author's unit: the question, its subject and terms, the seed passages and the pool. NOTHING of the
    AUTHOR's checklist (its facts, statements, quotes or marks) is in it."""
    return {
        "item_id": rec["item_id"],
        "class": rec["class"],
        "question": rec["question"],
        "subject": rec["subject"],
        "spellings": list(rec["terms"]),
        "passages": [
            {k: p.get(k) for k in ("passage_id", "language", "title", "text")}
            for p in seed["passages"]
        ],
        "pool": [{k: w[k] for k in ("window_id", "language", "text")} for w in pool],
    }


def reconcile_unit(
    item: str,
    question: str,
    facts: Sequence[Mapping[str, Any]],
    canon_of: Callable[[str], str | None],
) -> dict[str, Any]:
    """The reconciler's unit: every fact of both authors by ref, its statement and core mark, and each evidence
    entry by its id (``<ref>#e<n>``) with its quote and RECONCILE_CONTEXT characters of its canon before and after
    (the quoted window only). The reconciler names facts and entries by id, never re-types a quote (r1 m-6)."""
    out = []
    for f in facts:
        ev = []
        for n, e in enumerate(f["evidence"], 1):
            canon = canon_of(str(e["raw_sha256"])) or ""
            a, b = int(e["canon_char_start"]), int(e["canon_char_end"])
            ev.append(
                {
                    "id": f"{f['ref']}#e{n}",
                    "language": e.get("language"),
                    "before": canon[max(0, a - C.RECONCILE_CONTEXT) : a],
                    "quote": e["quote"],
                    "after": canon[b : b + C.RECONCILE_CONTEXT],
                }
            )
        out.append(
            {"ref": f["ref"], "statement": f["statement"], "core": bool(f["core"]), "evidence": ev}
        )
    return {"item_id": item, "question": question, "facts": out}


# ------------------------------------------------------------------------------------------------ prompts
def prompt_text(
    seat: str, sid: str, i: int, n: int, records: int, rubric: Path, render: Path, out: Path
) -> str:
    sha = sha_file(rubric)
    head = {
        "author": (
            f"You are one stateless question AUTHOR (shard {sid}, {i} of {n}) for the trial tranche T (CARD-TRIAL, "
            "AUTHOR seat). Report-only.\n"
            f"RUBRIC — read it and follow it exactly (the claimvalue authoring rubric with the trial's ADDENDUM; the "
            f"addendum governs where they differ): {rubric}\n  (rubric sha256 {sha})\n"
            f"INPUT — read it: {render}\n  ({records} seeds, one JSON object per line; each carries its seed_id, class, "
            "question_language and passages)\n"
            "For EACH seed write exactly one output object as the addendum's OUTPUT section specifies (one English "
            "question with its subject, spellings and 4-10 facts, or a refusal with one class). Quotes are copied "
            "VERBATIM from the passage text; they are verified character for character.\n"
        ),
        "second": (
            f"You are one stateless SECOND AUTHOR (shard {sid}, {i} of {n}) for the trial tranche T (CARD-TRIAL, "
            "SECOND seat). Report-only.\n"
            f"RUBRIC — read it and follow it exactly: {rubric}\n  (rubric sha256 {sha})\n"
            f"INPUT — read it: {render}\n  ({records} units, one JSON object per line; each carries its item_id, "
            "question, subject, spellings, passages and pool)\n"
            "For EACH unit write exactly one output object as the rubric's Output section specifies (your own "
            "checklist and one disposition for every window of the pool). Quotes are copied VERBATIM.\n"
        ),
        "reconcile": (
            f"You are one stateless RECONCILER (shard {sid}, {i} of {n}) for the trial tranche T (CARD-TRIAL, "
            "RECONCILE seat). Report-only.\n"
            f"RUBRIC — read it and follow it exactly: {rubric}\n  (rubric sha256 {sha})\n"
            f"INPUT — read it: {render}\n  ({records} units, one JSON object per line; each carries its item_id, "
            "question and the facts of two independent authors by ref)\n"
            "For EACH unit write exactly one output object as the rubric's Output section specifies (a decision for "
            "every fact and for the question, by ref; never a rewrite).\n"
        ),
    }[seat]
    hand = {
        "author": f'"shard {sid}: seeds N, questions Q, refused R by class {{...}}, facts F"',
        "second": f'"shard {sid}: units N, records R, facts F, windows by disposition {{...}}"',
        "reconcile": f'"shard {sid}: units N, records R, facts by decision {{...}}, questions dropped D"',
    }[seat]
    return (
        head
        + f"Write ALL objects, one per line, in the input's order, to exactly this OUTPUT path and nowhere else: {out}\n"
        "Read no other file. Write no other file.\n"
        f"HAND-BACK (COUNTS ONLY — no question, fact, quote, unit id or seed id): {hand}.\n"
    )


# ------------------------------------------------------------------------------------------------ staging
def stage_dirs(run: Path) -> tuple[Path, Path]:
    run = Path(run).absolute()
    return run / "local-only", run / "stage"


def next_wave(run: Path, seat: str) -> str:
    _lo, st = stage_dirs(run)
    n = len(list(st.glob(f"{seat}-*.json"))) if st.is_dir() else 0
    return f"{seat}-{n + 1:02d}"


def pack_units(
    units: Sequence[Mapping[str, Any]], unit_key: str, fixed: int, budget: int = C.SHARD_BUDGET
) -> list[list[Mapping[str, Any]]]:
    """Shards by measured bytes (gradekit.shard_budget.pack_by_bytes), each shard's units in their given order."""
    lines = [
        (i, len((json.dumps(u, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")))
        for i, u in enumerate(units)
    ]
    try:
        bins = SB.pack_by_bytes(lines, budget=budget, unit_cap=C.UNIT_CAP, fixed=fixed)
    except SB.BudgetRefused as exc:
        raise Refused(str(exc)) from exc
    return [[units[i] for i in sorted(b)] for b in bins]


def stage(
    run: Path,
    seat: str,
    groups: Sequence[Sequence[Mapping[str, Any]]],
    unit_key: str,
    contexts: Mapping[str, Any],
    *,
    agents_dir: Path,
    wave: str | None = None,
    extra: Mapping[str, Any] | None = None,
    budget: int = C.SHARD_BUDGET,
) -> dict[str, Any]:
    """Stage one wave of ``seat``: ``groups`` are the shards' units (already grouped). ``contexts`` {unit id: what
    acceptance needs, text included} goes to the local-only registry. Written once; a staged wave is never re-cut.
    The installed definitions in ``agents_dir`` are checked first (:func:`require_installed`)."""
    if seat not in SEATS:
        raise Refused(f"unknown seat {seat!r}")
    require_installed(agents_dir)
    lo, st = stage_dirs(run)
    wave = wave or next_wave(run, seat)
    if (st / f"{wave}.json").exists():
        raise Refused(f"wave {wave} is already staged: a staged wave is never re-cut")
    groups = [g for g in groups if g]
    if not groups:
        raise Refused(f"wave {wave}: nothing to stage")
    agent, _rel = SEATS[seat]
    rubric = rubric_path(seat)
    ub = rubric.stat().st_size
    planned: list[tuple[Path, str]] = []
    rows: list[dict[str, Any]] = []
    shard_units: dict[str, list[str]] = {}
    for i, g in enumerate(groups, 1):
        sid = f"{wave}-{i:02d}"
        render_p = local_only(lo / "stage" / wave / f"{sid}.render.jsonl")
        prompt_p = local_only(lo / "stage" / wave / f"{sid}.prompt.txt")
        out_p = local_only(lo / "stage" / wave / "out" / f"{sid}.jsonl")
        render = dump_jsonl(g)
        prompt = prompt_text(seat, sid, i, len(groups), len(g), rubric, render_p, out_p)
        rb, pb = len(render.encode("utf-8")), len(prompt.encode("utf-8"))
        if rb + pb + ub > budget:
            raise Refused(
                f"shard {sid}: {rb + pb + ub} bytes is over the byte budget {budget} (LANE.14)"
            )
        ids = [str(u[unit_key]) for u in g]
        if len(set(ids)) != len(ids):
            raise Refused(f"shard {sid}: a unit id occurs twice")
        shard_units[sid] = ids
        man = {
            "shards": [
                {
                    "shard_id": sid,
                    "agent": agent,
                    "prompt_path": str(prompt_p),
                    "render_path": str(render_p),
                    "output_path": str(out_p),
                    "rubric_path": str(rubric),
                }
            ]
        }
        planned += [
            (render_p, render),
            (prompt_p, prompt),
            (local_only(lo / "manifests" / f"{sid}.json"), json.dumps(man, indent=1) + "\n"),
        ]
        rows.append(
            {
                "shard_id": sid,
                "records": len(g),
                "prompt_path": str(prompt_p),
                "render_path": str(render_p),
                "output_path": str(out_p),
                "render_bytes": rb,
                "prompt_bytes": pb,
                "rubric_bytes": ub,
                "render_sha256": sha_text(render),
                "prompt_sha256": sha_text(prompt),
            }
        )
    all_ids = [x for v in shard_units.values() for x in v]
    if len(set(all_ids)) != len(all_ids):
        raise Refused(f"wave {wave}: a unit is in two shards")
    for p, t in planned:
        excl_write(p, t)
    (lo / "stage" / wave / "out").mkdir(parents=True, exist_ok=True)
    excl_write(
        local_only(lo / "registry" / f"{wave}.json"),
        json.dumps(
            {
                "wave": wave,
                "seat": seat,
                "shards": shard_units,
                "units": {k: contexts[k] for k in all_ids},
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
    )
    rec = {
        "wave": wave,
        "seat": seat,
        "agent": agent,
        "model": AGENT_MODEL,
        "rubric_sha256": sha_file(rubric),
        "kit_sha256": kit_sha(),
        "card_sha256": C.CARD_SHA256,
        "byte_budget": budget,
        "units": len(all_ids),
        "shards": rows,
        **dict(extra or {}),
    }
    st.mkdir(parents=True, exist_ok=True)
    excl_write(st / f"{wave}.json", json.dumps(rec, sort_keys=True, indent=1) + "\n")
    return rec


def fixed_bytes(seat: str) -> int:
    """Prompt + rubric bytes reserved a shard when packing (the longest prompt this kit writes, plus margin)."""
    long = Path("/" + "x" * 150)
    return (
        len(prompt_text(seat, "x" * 20, 99, 99, 999, rubric_path(seat), long, long).encode())
        + rubric_path(seat).stat().st_size
        + 512
    )


def dispatch_lines(rec: Mapping[str, Any], run: Path | str = "<run>") -> list[str]:
    """The operator's lines for one staged wave. m-1: the meter is read BEFORE the dispatch (its ADMISSION line, and
    for an authoring seat the AUTHORING STOP), and the wave is dispatched only on its exit 0."""
    wave = rec.get("wave", "<wave>")
    authoring = C.METER_ROLES.get(str(rec.get("seat")), "author") == "author"
    return (
        [
            f"DISPATCH-METER BEFORE dispatching wave {wave}: python -m trialkit meter --runs {run}"
            + ("" if authoring else " <the authoring run root>")
            + " --transcripts <every transcripts directory of the trial> --approved "
            + f"{C.APPROVED_TOTAL} --ruling {C.APPROVED_RULING} --wave {wave} -> read its ADMISSION line"
            + (" and its AUTHORING STOP line" if authoring else "")
            + "; dispatch ONLY on exit 0, and only after every earlier dispatch has ended (exit 3 STOP: not "
            "dispatched; exit 2 REFUSED: fix the cause)"
        ]
        + [
            f"DISPATCH shard={s['shard_id']} subagent_type={rec['agent']} prompt={s['prompt_path']}"
            for s in rec["shards"]
        ]
        + [
            "DISPATCH-RULE mark each shard first (audit-mark); the dispatch prompt IS the prompt file path (LANE.05); "
            "the advisor is OFF (OI-970); audit each shard's transcript before its output is read; the meter is read "
            "again before the next wave"
        ]
    )


def stage_records(run: Path, seat: str | None = None) -> list[dict[str, Any]]:
    _lo, st = stage_dirs(run)
    recs = (
        [json.loads(p.read_text(encoding="utf-8")) for p in sorted(st.glob("*.json"))]
        if st.is_dir()
        else []
    )
    return [r for r in recs if seat is None or r["seat"] == seat]


def registry(run: Path, wave: str) -> dict[str, Any]:
    lo, _st = stage_dirs(run)
    return json.loads((lo / "registry" / f"{wave}.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------------------ the audit door
def round_audit() -> Any:
    from oi791s1 import stagekit
    from oi791s1.pins import Refused as S1Refused

    try:
        return stagekit.round_audit()
    except S1Refused as exc:
        raise Refused(str(exc)) from exc


def mark(run: Path, shard_id: str) -> dict[str, Any]:
    ra = round_audit()
    lo, _st = stage_dirs(run)
    try:
        return ra.mark(lo, shard_id, [shard_id])
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def audit(run: Path, shard_id: str, transcripts: Sequence[Path]) -> tuple[int, dict[str, Any]]:
    ra = round_audit()
    lo, _st = stage_dirs(run)
    try:
        return ra.audit(lo, shard_id, [Path(t) for t in transcripts])
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def require_audit(run: Path, shard_id: str) -> None:
    ra = round_audit()
    lo, _st = stage_dirs(run)
    try:
        ra.require_audit(lo, shard_id)
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def audit_clean(run: Path, shard_id: str) -> bool:
    """Q10's reading of one shard: its audit record is clean and was taken on the output now in place."""
    lo, _st = stage_dirs(run)
    p = lo / "passes" / f"{shard_id}.audit.json"
    if not p.is_file():
        return False
    rec = json.loads(p.read_text(encoding="utf-8"))
    out = next(
        (
            s["output_path"]
            for r in stage_records(run)
            for s in r["shards"]
            if s["shard_id"] == shard_id
        ),
        None,
    )
    if out is None or not Path(out).is_file():
        return False
    return rec.get("ok") is True and (rec.get("outputs") or {}).get(shard_id) == sha_file(out)


def installed_problems(agents_dir: Path) -> list[str]:
    """Each of CHECKED_TYPES installed in ``agents_dir`` is byte-equal to the kit's fork file and states AGENT_MODEL and
    AGENT_EFFORT. Reads only; the kit's own agents directory refuses (it would compare the kit with itself)."""
    if Path(agents_dir).resolve() == KIT_AGENTS.resolve():
        return [f"{agents_dir} is the kit's own agents directory, not the installed definitions"]
    problems: list[str] = []
    for t in CHECKED_TYPES:
        fork, inst = KIT_AGENTS / f"{t}.md", Path(agents_dir) / f"{t}.md"
        if not inst.is_file():
            problems.append(f"{t}: not installed")
            continue
        raw = inst.read_bytes()
        if raw != fork.read_bytes():
            problems.append(f"{t}: installed bytes differ from the kit's fork file")
        head = raw.decode("utf-8", errors="replace").split("\n---\n", 1)[0]
        fm = {k.strip(): v.strip() for k, _, v in (x.partition(":") for x in head.splitlines())}
        if fm.get("model") != AGENT_MODEL:
            problems.append(f"{t}: model {fm.get('model')!r}")
        if fm.get("effort") != AGENT_EFFORT:
            problems.append(f"{t}: effort {fm.get('effort')!r}")
    return problems


def require_installed(agents_dir: Path) -> None:
    """The staging door: :func:`installed_problems` is empty, or nothing is written."""
    if why := installed_problems(agents_dir):
        raise Refused("staging refused, nothing written: " + "; ".join(why))


def verify_installed(agents_dir: Path, run: Path) -> list[str]:
    """:func:`installed_problems`, then round_audit's own read (Read/Write only, the model floor), which records the
    installed shas under the run's local-only/passes."""
    if problems := installed_problems(agents_dir):
        return problems
    ra = round_audit()
    lo, _st = stage_dirs(run)
    try:
        ra.check_installed(Path(agents_dir), list(CHECKED_TYPES), lo)
    except ra.AuditError as exc:
        return [str(exc)]
    return []


def read_output(path: Path, shard_id: str) -> list[Any]:
    from .util import read_jsonl

    try:
        return read_jsonl(path)
    except ValueError as exc:
        raise Refused(
            f"shard {shard_id}: its output does not parse as JSON lines (re-dispatch the shard)"
        ) from exc


def shard_outputs(
    run: Path, wave: str, unit_key: str, *, audited: bool = True
) -> tuple[dict[str, tuple[str, dict[str, Any]]], list[str]]:
    """{unit id: (shard id, its output record)} of a staged wave, and the shards with no output yet. A shard whose
    outputs do not cover its units one to one refuses (re-dispatch). A shard is read only after its clean audit."""
    reg = registry(run, wave)
    rec = next(r for r in stage_records(run) if r["wave"] == wave)
    got: dict[str, tuple[str, dict[str, Any]]] = {}
    pending: list[str] = []
    for s in rec["shards"]:
        sid = s["shard_id"]
        op = Path(s["output_path"])
        if not op.is_file():
            pending.append(sid)
            continue
        if audited:
            require_audit(run, sid)
        rows = [r for r in read_output(op, sid) if isinstance(r, dict)]
        ids = [str(r.get(unit_key)) for r in rows]
        if sorted(ids) != sorted(reg["shards"][sid]):
            raise Refused(
                f"shard {sid}: its outputs do not cover its units one to one (re-dispatch the shard)"
            )
        for r in rows:
            got[str(r[unit_key])] = (sid, r)
    return got, pending
