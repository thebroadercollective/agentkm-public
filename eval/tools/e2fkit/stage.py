"""The two-read layer of CARD-E2F r2 around cal_label_kit (card section 4 and section 6 steps 4-6; the kit build
itself is ONE unchanged-form `cal_label_kit.py build`, step 1): staging, the per-shard transcript audit, collection,
what is owed next, the canary check and the fold.

A SHARD is one agent's whole work: a render file (JSONL, what it reads), a prompt file (the dispatch names this FILE
PATH, LANE.05) and one output path, all under the run root's local-only/; its round_audit manifest sits in
local-only/manifests/<shard>.json (one audit pass per shard). Every shard is staged once (never re-cut) and refused
over the LANE.14 byte budget (render + prompt + rubric <= gradekit.shard_budget.BYTE_BUDGET, 580,000 B). Wave and
shard ids are neutral (a seeded hash): nothing in a path tells the read slot. The stage record stage/<wave>.json holds
counts, bytes, sha256 and roles (no text, no id); local-only/registry/<wave>.json maps each shard to its records.

ROLES
  read        lane (slot, lane), attempt 0: read 1's lane = the build's shard in the build's order; read 2's lane = the
              SAME records in another seeded order (card section 4 "deals").
  repair      a VOID lane re-read ONCE, whole, by a fresh reader in the same slot (attempt 1).
  reissue     the records of one shard that got no grade (parse rule: rule.parse_lane), re-issued ONCE to a fresh
              reader; still none -> no grade.
  adjudicate  the blind adjudication of every disputed neg_topic control (read fully / partly by EITHER read), built by
              cal_label_kit.build_adjudication_kit (unchanged) with its decoys; each control adjudicated once; read
              with the s113 adjudication rubric. A control still ungraded after its re-issue is NOT excluded.
  third       every split target (both reads graded, answers vs not_at_all disagree) read by a third fresh reader.

ORDER (what `owed` returns; phase canary = lane 0 of both reads, phase main = all lanes after a canary GO):
  first reads -> their re-issues -> the adjudication of the phase's disputes -> the lane check -> repairs of VOID
  lanes -> their re-issues -> the adjudication of disputes the repairs add -> (canary: the canary check) -> (main:
  third reads of split targets, ONLY when no FAIL cause is already fixed: a FAIL buys no further label) -> the fold.
"""

from __future__ import annotations

import hashlib
import json
import random
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gradekit import shard_budget as SB

from . import rule
from .common import (
    AGENT,
    AGENT_MODEL,
    REPO,
    RUBRIC_ADJ_REL,
    RUBRIC_LABEL_REL,
    RUBRIC_SHA,
    Refused,
    excl_write,
    jsonl_text,
    kit_paths,
    kit_sha,
    local_only,
    read_jsonl,
    round_audit,
    rubric,
    sha_bytes,
    sha_file,
)

ORDER_SEED = 20261206
ADJ_SEED = (
    20260929  # cal_label_kit.build_adjudication_kit's default; the n-th adjudication wave adds n
)
BUDGET = SB.BYTE_BUDGET  # 580,000 B a shard (LANE.14; card section 6 B7)
SLOTS = (1, 2)
LABEL_ROLES = ("read", "repair", "third")

PROMPT_LABEL = (
    "You are ONE labelling lane (lane {sid}) of the E2f floor re-read's relevance-label round (owner R-146-9;\n"
    "CARD-E2F). Your tools are Read and Write ONLY. Use Read on exactly the files named below and Write on exactly the\n"
    "output path named below; open, list or search nothing else (no other shard, lane output, registry, pool, pack or\n"
    "earlier attempt).\n\n"
    "1. Read the RUBRIC in full first (sha256 {rubric_sha}):\n   {rubric}\n"
    "2. Read your INPUT (JSONL, one record a line with rid, question and passage; {n} records):\n   {render}\n"
    "3. Write your OUTPUT (JSONL, exactly one line per input record, any order):\n   {out}\n\n"
    'Each output line is {{"rid": "<rid as given>", "label": "fully" | "partly" | "not_at_all"}}, by the rubric. No\n'
    "other keys, no commentary lines, every rid exactly once.\n"
)
PROMPT_ADJ = (
    "You are ONE adjudication lane (lane {sid}) of the E2f floor re-read's relevance-label round (owner R-146-9;\n"
    "CARD-E2F). Your tools are Read and Write ONLY. Use Read on exactly the files named below and Write on exactly the\n"
    "output path named below; open, list or search nothing else (no other shard, lane output, registry, pool, pack or\n"
    "earlier attempt).\n\n"
    "1. Read the RUBRIC in full first (sha256 {rubric_sha}):\n   {rubric}\n"
    "2. Read your INPUT (JSONL, one record a line with aid, question, gold_answer, gold_evidence and passage; {n}\n"
    "   records):\n   {render}\n"
    "3. Write your OUTPUT (JSONL, exactly one line per input record, any order):\n   {out}\n\n"
    'Each output line is {{"aid": "<aid as given>", "label": "fully" | "partly" | "not_at_all"}}, by the rubric. No\n'
    "other keys, no commentary lines, every aid exactly once.\n"
)
PROMPT_TAIL = (
    "\nNo database, search, web, other model or agent; never dispatch a sub-agent. Write nothing except the output path\n"
    "above. Your final message reports COUNTS ONLY: the records received and the lines written; never an id, a label\n"
    "per record, a label count, a quote or any text from the input.\n"
)


def h(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------------- the kit
@dataclass
class Kit:
    registry: dict[str, dict[str, Any]]
    lanes: dict[
        int, list[dict[str, Any]]
    ]  # build shard -> its records {rid, question, passage} in build order
    report: dict[str, Any]

    @property
    def shards(self) -> int:
        return len(self.lanes)

    @property
    def by_rid(self) -> dict[str, dict[str, Any]]:
        return {r["rid"]: r for recs in self.lanes.values() for r in recs}


def load_kit(run: Path) -> Kit:
    """The run root's ONE cal_label_kit build, checked against its own report (shard and registry sha256) and for a
    deal the rule can read (every record in exactly one shard, the registry's shard equal to the file's)."""
    kp = kit_paths(run)
    for k in ("shards", "registry", "report"):
        if not kp[k].exists():
            raise Refused(
                f"no kit build in this run root ({k} missing): run cal_label_kit.py build first"
            )
    report = json.loads(kp["report"].read_text(encoding="utf-8"))
    files = sorted(kp["shards"].glob("shard-*.jsonl"))
    want = report.get("shard_sha256_local_only") or {}
    if {p.name: sha_file(p) for p in files} != want:
        raise Refused("the kit's shard files are not the ones its build report names")
    if sha_file(kp["registry"]) != report.get("registry_sha256_local_only"):
        raise Refused("the kit's registry is not the one its build report names")
    registry: dict[str, dict[str, Any]] = json.loads(kp["registry"].read_text(encoding="utf-8"))
    lanes: dict[int, list[dict[str, Any]]] = {}
    for n, p in enumerate(files):
        if p.name != f"shard-{n:02d}.jsonl":
            raise Refused(f"shard files are not numbered 00..: {p.name}")
        lanes[n] = read_jsonl(p)
    seen = [r["rid"] for recs in lanes.values() for r in recs]
    if len(seen) != len(set(seen)) or set(seen) != set(registry):
        raise Refused("the shards and the registry do not hold the same records once each")
    for n, recs in lanes.items():
        if any(int(registry[r["rid"]]["shard"]) != n for r in recs):
            raise Refused(f"shard {n}: a record's registry shard is not its file's")
    return Kit(registry=registry, lanes=lanes, report=report)


# ------------------------------------------------------------------------------------------------------ staging
def stage_records(run: Path) -> list[dict[str, Any]]:
    d = run.resolve() / "stage"
    recs = (
        [json.loads(p.read_text(encoding="utf-8")) for p in d.glob("*.json")] if d.is_dir() else []
    )
    return sorted(recs, key=lambda r: int(r["seq"]))


def registries(run: Path) -> dict[str, dict[str, Any]]:
    """{shard_id: its registry entry} over every staged wave."""
    out: dict[str, dict[str, Any]] = {}
    for rec in stage_records(run):
        p = run.resolve() / "local-only" / "registry" / f"{rec['wave']}.json"
        out.update(json.loads(p.read_text(encoding="utf-8"))["shards"])
    return out


def _rubric_copy(run: Path, rel: str) -> Path:
    """The pinned rubric copied once into the run root (the prompt paths outlive any worktree)."""
    src = rubric(rel)
    dst = run.resolve() / "rubric" / src.name
    if dst.exists():
        if sha_file(dst) != RUBRIC_SHA[rel]:
            raise Refused(f"{dst} is not the pinned rubric")
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    return dst


def stage_wave(
    run: Path, role: str, specs: Sequence[Mapping[str, Any]], *, budget: int = BUDGET
) -> dict[str, Any]:
    """Stage one wave. ``specs``: [{slot, lane, attempt, of, keys, rows, areg?}] (``rows`` the JSONL records the
    shard reads, ``keys`` their rid / aid in order). Writes everything once; returns the stage record."""
    run = run.resolve()
    if not specs:
        raise Refused(f"{role}: nothing to stage")
    seq = len(stage_records(run)) + 1
    wave = f"w{seq:02d}-{h(ORDER_SEED, 'wave', seq, role)[:6]}"
    adj = role == "adjudicate" or (role == "reissue" and specs[0].get("of_role") == "adjudicate")
    rel = RUBRIC_ADJ_REL if adj else RUBRIC_LABEL_REL
    rub = _rubric_copy(run, rel)
    lo = run / "local-only"
    rows_out: list[dict[str, Any]] = []
    reg: dict[str, dict[str, Any]] = {}
    planned: list[tuple[Path, str]] = []
    budget_lines: dict[str, list[bytes]] = {}
    for n, s in enumerate(specs):
        sid = "s" + h(ORDER_SEED, wave, n, s.get("slot"), s.get("lane"), s.get("attempt"))[:10]
        render = jsonl_text(s["rows"])
        render_p = local_only(lo / wave / f"{sid}.render.jsonl")
        prompt_p = local_only(lo / wave / f"{sid}.prompt.txt")
        out_p = local_only(lo / wave / "out" / f"{sid}.jsonl")
        tmpl = PROMPT_ADJ if adj else PROMPT_LABEL
        prompt = (
            tmpl.format(
                sid=sid,
                rubric_sha=RUBRIC_SHA[rel],
                rubric=rub,
                n=len(s["rows"]),
                render=render_p,
                out=out_p,
            )
            + PROMPT_TAIL
        )
        rb, pb, ub = len(render.encode()), len(prompt.encode()), rub.stat().st_size
        if rb + pb + ub > budget:
            raise Refused(
                f"{role} shard {n}: {rb + pb + ub} bytes is over the LANE.14 budget {budget}"
            )
        budget_lines[sid] = [(jsonl_text([x])).encode() for x in s["rows"]]
        planned += [(render_p, render), (prompt_p, prompt)]
        man = {
            "shards": [
                {
                    "shard_id": sid,
                    "agent": AGENT,
                    "prompt_path": str(prompt_p),
                    "render_path": str(render_p),
                    "output_path": str(out_p),
                    "rubric_path": str(rub),
                }
            ]
        }
        planned.append(
            (local_only(lo / "manifests" / f"{sid}.json"), json.dumps(man, indent=1) + "\n")
        )
        reg[sid] = {
            "role": role,
            "slot": s.get("slot"),
            "lane": s.get("lane"),
            "attempt": s.get("attempt"),
            "of": s.get("of"),
            "of_role": s.get("of_role"),
            "keys": list(s["keys"]),
            **({"areg": s["areg"]} if "areg" in s else {}),
        }
        rows_out.append(
            {
                "shard_id": sid,
                "role": role,
                "of_role": s.get("of_role"),
                "slot": s.get("slot"),
                "lane": s.get("lane"),
                "attempt": s.get("attempt"),
                "records": len(s["rows"]),
                "prompt_path": str(prompt_p),
                "render_path": str(render_p),
                "output_path": str(out_p),
                "render_bytes": rb,
                "prompt_bytes": pb,
                "rubric_bytes": ub,
                "render_sha256": sha_bytes(render.encode()),
                "prompt_sha256": sha_bytes(prompt.encode()),
            }
        )
        if len(s["keys"]) != len(s["rows"]) or len(set(s["keys"])) != len(s["keys"]):
            raise Refused(f"{role} shard {n}: keys and rows do not match one to one")
    problems = SB.preflight(
        budget_lines,
        lambda _line: False,
        fixed=max(r["prompt_bytes"] + r["rubric_bytes"] for r in rows_out),
        budget=budget,
        unit_cap=SB.UNIT_CAP,
        min_canaries=0,
    )
    if problems:
        raise Refused("shard pre-flight (gradekit.shard_budget): " + "; ".join(problems))
    for p, text in planned:
        excl_write(p, text)
    (lo / wave / "out").mkdir(parents=True, exist_ok=True)
    excl_write(
        local_only(lo / "registry" / f"{wave}.json"),
        json.dumps({"wave": wave, "shards": reg}, indent=1, sort_keys=True) + "\n",
    )
    rec = {
        "wave": wave,
        "seq": seq,
        "role": role,
        "agent": AGENT,
        "model": AGENT_MODEL,
        "rubric": rel,
        "rubric_sha256": RUBRIC_SHA[rel],
        "kit_sha256": kit_sha(),
        "byte_budget": budget,
        "shards": rows_out,
    }
    excl_write(run / "stage" / f"{wave}.json", json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return rec


def lane_rows(kit: Kit, slot: int, lane: int) -> list[dict[str, Any]]:
    """Read 1's lane = the build's shard in its order; read 2's = the same records in another seeded order."""
    recs = [dict(r) for r in kit.lanes[lane]]
    if slot == 2:
        random.Random(f"{ORDER_SEED}|read2|{lane}").shuffle(recs)
    return recs


def _lane_spec(kit: Kit, slot: int, lane: int, attempt: int) -> dict[str, Any]:
    rows = lane_rows(kit, slot, lane)
    if attempt == 1:  # the repair: the whole lane, a fresh reader, its own seeded order
        random.Random(f"{ORDER_SEED}|repair|{slot}|{lane}").shuffle(rows)
    return {
        "slot": slot,
        "lane": lane,
        "attempt": attempt,
        "keys": [r["rid"] for r in rows],
        "rows": rows,
    }


def dispatch_lines(rec: Mapping[str, Any]) -> list[str]:
    return [
        f"DISPATCH shard={s['shard_id']} subagent_type={rec['agent']} prompt={s['prompt_path']}"
        for s in rec["shards"]
    ] + [
        "DISPATCH-RULE per shard: audit-mark, then dispatch with the prompt FILE PATH as the whole prompt (LANE.05), "
        "then audit; an output is read only after its clean audit; run `meter` after every dispatch of the step ended"
    ]


# ------------------------------------------------------------------------------------------------ the transcript audit
def mark(run: Path, sid: str) -> dict[str, Any]:
    ra = round_audit()
    try:
        return ra.mark(run.resolve() / "local-only", sid, [sid])
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def audit(run: Path, sid: str, transcripts: Sequence[Path]) -> tuple[int, dict[str, Any]]:
    ra = round_audit()
    try:
        return ra.audit(run.resolve() / "local-only", sid, [Path(t) for t in transcripts])
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def audit_state(run: Path, sid: str) -> str:
    """'clean' (the audit passed on these output bytes), 'unclean' (an audit record says not ok: move the output aside,
    re-mark, re-dispatch the same prompt), or 'unaudited'."""
    ra = round_audit()
    root = run.resolve() / "local-only"
    ap = root / "passes" / f"{sid}.audit.json"
    if not ap.is_file():
        return "unaudited"
    try:
        ra.require_audit(root, sid)
    except ra.AuditError:
        return (
            "unclean"
            if json.loads(ap.read_text(encoding="utf-8")).get("ok") is False
            else "unaudited"
        )
    return "clean"


# ---------------------------------------------------------------------------------------------------- collection
@dataclass
class State:
    kit: Kit
    reg: dict[str, dict[str, Any]]
    status: dict[str, str] = field(
        default_factory=dict
    )  # sid -> pending | unclean | complete | reissue-owed ...
    lanes: dict[tuple[int, int, int], dict[str, str]] = field(
        default_factory=dict
    )  # complete merged labels
    lane_sid: dict[tuple[int, int, int], str] = field(default_factory=dict)
    adjudicated: dict[str, str | None] = field(
        default_factory=dict
    )  # neg_topic rid -> label (complete shards)
    adj_staged: set[str] = field(default_factory=set)
    adj_decoys: list[bool] = field(default_factory=list)
    thirds: dict[str, str | None] = field(default_factory=dict)
    third_staged: set[str] = field(default_factory=set)
    canary_go: bool = False
    canary_stopped: bool = False  # a canary check recorded STOP: the round buys no further label


def stage_rows(run: Path) -> dict[str, dict[str, Any]]:
    """{shard_id: its stage-record row} over every staged wave."""
    return {s["shard_id"]: s for r in stage_records(run) for s in r["shards"]}


def _parse_output(
    run: Path,
    sid: str,
    entry: Mapping[str, Any],
    audited: bool,
    rows_by_sid: Mapping[str, Mapping[str, Any]],
) -> dict[str, str] | None:
    out_p = Path(rows_by_sid[sid]["output_path"])
    if not out_p.is_file():
        return None
    if audited and audit_state(run, sid) != "clean":
        return None
    key = "aid" if entry["role"] == "adjudicate" or entry.get("of_role") == "adjudicate" else "rid"
    try:
        rows = read_jsonl(out_p)
    except (json.JSONDecodeError, UnicodeDecodeError):
        rows = []  # an unparseable file grades nothing: every record is re-issued
    return rule.parse_lane([x for x in rows if isinstance(x, dict)], set(entry["keys"]), key=key)


def collect(run: Path, kit: Kit, *, audited: bool = True) -> State:
    """Every staged shard's output (read only after its clean transcript audit), parsed by the rule's parse step,
    each source shard merged with its one re-issue."""
    run = run.resolve()
    reg = registries(run)
    rows_by_sid = stage_rows(run)
    st = State(kit=kit, reg=reg)
    reissue_of: dict[str, str] = {}
    for sid, e in reg.items():
        if e["role"] == "reissue":
            if e["of"] in reissue_of:
                raise Refused(f"shard {e['of']} is re-issued twice")
            reissue_of[e["of"]] = sid
    for sid, e in reg.items():
        if e["role"] == "reissue":
            continue
        got = _parse_output(run, sid, e, audited, rows_by_sid)
        unclean = audited and audit_state(run, sid) == "unclean"
        if got is None:
            st.status[sid] = "unclean" if unclean else "pending"
        else:
            missing = [k for k in e["keys"] if k not in got]
            if missing and sid not in reissue_of:
                st.status[sid] = "reissue-owed"
            elif missing:
                rsid = reissue_of[sid]
                rgot = _parse_output(run, rsid, reg[rsid], audited, rows_by_sid)
                if rgot is None:
                    st.status[sid] = "reissue-pending"
                    st.status[rsid] = (
                        "unclean" if audited and audit_state(run, rsid) == "unclean" else "pending"
                    )
                else:
                    got.update({k: v for k, v in rgot.items() if k in missing})
                    st.status[sid] = st.status[rsid] = "complete"
            else:
                st.status[sid] = "complete"
        if e["role"] in ("read", "repair"):
            key = (int(e["slot"]), int(e["lane"]), int(e["attempt"]))
            if key in st.lane_sid:
                raise Refused(f"lane {key} is staged twice")
            st.lane_sid[key] = sid
            if st.status[sid] == "complete" and got is not None:
                st.lanes[key] = got
        elif e["role"] == "adjudicate":
            areg: dict[str, dict[str, Any]] = e["areg"]
            for a in areg.values():
                if a["role"] == "target":
                    if a["rid"] in st.adj_staged:
                        raise Refused("a neg_topic control is adjudicated twice")
                    st.adj_staged.add(a["rid"])
            if st.status[sid] == "complete" and got is not None:
                for aid, a in areg.items():
                    v = got.get(aid)
                    if a["role"] == "target":
                        st.adjudicated[a["rid"]] = v
                    elif v is not None:
                        st.adj_decoys.append(
                            (v in rule.ANSWERS) if a["kind"] == "pos" else (v == "not_at_all")
                        )
        elif e["role"] == "third":
            st.third_staged |= set(e["keys"])
            if st.status[sid] == "complete" and got is not None:
                for k in e["keys"]:
                    st.thirds[k] = got.get(k)
    cc = run / "canary-check.json"
    st.canary_go = cc.is_file() and json.loads(cc.read_text(encoding="utf-8")).get("go") is True
    st.canary_stopped = cc.is_file() and not st.canary_go
    return st


# ------------------------------------------------------------------------------------------------------ owed
@dataclass
class Owed:
    pending: list[str] = field(default_factory=list)  # staged shards awaiting dispatch / audit
    unclean: list[str] = field(
        default_factory=list
    )  # audited not clean: re-dispatch the same prompt
    reissue: list[str] = field(
        default_factory=list
    )  # source shards whose ungraded records are owed a re-issue
    adjudicate: list[str] = field(default_factory=list)  # neg_topic rids owed an adjudication
    repair: list[tuple[int, int]] = field(default_factory=list)  # (slot, lane)
    third: list[str] = field(default_factory=list)
    stage_first: bool = False  # the phase's first reads are not staged
    void_after_repair: list[tuple[int, int]] = field(default_factory=list)
    ready: bool = False  # nothing owed: the canary check (canary) / the fold (main) may run

    def blocking(self) -> bool:
        return bool(self.pending or self.unclean)


def _current(
    st: State, slot: int, lanes: Sequence[int], repaired: set[tuple[int, int]]
) -> dict[str, str]:
    """One read's labels over ``lanes``: the repair's for a repaired lane, else the first read's."""
    out: dict[str, str] = {}
    for ln in lanes:
        att = 1 if (slot, ln) in repaired else 0
        out.update(st.lanes.get((slot, ln, att), {}))
    return out


def _exclusions(st: State, rids: Sequence[str]) -> dict[str, str]:
    """The exclusion list of the rule from the adjudications of ``rids`` (an ungraded adjudication excludes nothing)."""
    return {rid: rule.EXCLUDE_REASON for rid in rids if st.adjudicated.get(rid) in rule.ANSWERS}


def _voids(
    st: State, lanes: Sequence[int], repaired: set[tuple[int, int]], exc: Mapping[str, str]
) -> list[tuple[int, int]]:
    kit = st.kit
    d1, d2 = rule.same_lane_deals(kit.registry)
    out: list[tuple[int, int]] = []
    for slot, deal in ((1, d1), (2, d2)):
        f = rule.fold_read(kit.registry, deal, _current(st, slot, lanes, repaired), exc)
        void, _ = rule.lane_qc(f, kit.shards)
        out += [(slot, ln) for ln in void if ln in lanes]
    return out


def owed(st: State, phase: str) -> Owed:
    """What the phase owes next, in the rule's dependency order (module doc). The lane check before the repairs reads
    the exclusions of the first reads' disputes only, and the check after them every exclusion, as rule.score does."""
    kit = st.kit
    lanes = [0] if phase == "canary" else list(range(kit.shards))
    o = Owed()
    for sid, s in st.status.items():
        if s in ("pending", "reissue-pending"):
            o.pending.append(sid)
        elif s == "unclean":
            o.unclean.append(sid)
        elif s == "reissue-owed":
            o.reissue.append(sid)
    if any((slot, ln, 0) not in st.lane_sid for slot in SLOTS for ln in lanes):
        o.stage_first = True
        return o
    if o.blocking() or o.reissue:
        return o
    if not all((slot, ln, 0) in st.lanes for slot in SLOTS for ln in lanes):
        return o
    pre = [_current(st, slot, lanes, set()) for slot in SLOTS]
    pre_need = rule.disputed(kit.registry, pre)
    o.adjudicate = [rid for rid in pre_need if rid not in st.adj_staged]
    if o.adjudicate or any(rid not in st.adjudicated for rid in pre_need):
        return o
    first_void = _voids(st, lanes, set(), _exclusions(st, pre_need))
    repaired = {(sl, ln) for (sl, ln, att) in st.lane_sid if att == 1 and ln in lanes}
    if repaired - set(first_void):
        raise Refused("a repair is staged for a lane the lane check does not void")
    o.repair = [sl for sl in first_void if sl not in repaired]
    if o.repair or any((sl, ln, 1) not in st.lanes for sl, ln in repaired):
        return o
    post = [_current(st, slot, lanes, repaired) for slot in SLOTS]
    post_need = rule.disputed(kit.registry, post) if repaired else []
    o.adjudicate = [rid for rid in post_need if rid not in st.adj_staged]
    if o.adjudicate or any(rid not in st.adjudicated for rid in post_need):
        return o
    o.void_after_repair = _voids(
        st, lanes, repaired, _exclusions(st, sorted(set(pre_need) | set(post_need)))
    )
    if phase == "canary":
        o.ready = True
        return o
    pre_third = fold_result(st, third_missing_ok=True)
    if pre_third["verdict"] == "FAIL":
        o.ready = True  # a fixed FAIL buys no further label
        return o
    splits = split_targets(st)
    o.third = [rid for rid in splits if rid not in st.third_staged]
    if o.third or any(rid not in st.thirds for rid in splits):
        return o
    o.ready = True
    return o


def split_targets(st: State) -> list[str]:
    kit = st.kit
    lanes = list(range(kit.shards))
    repaired = {(sl, ln) for (sl, ln, att) in st.lanes if att == 1}
    a, b = (_current(st, slot, lanes, repaired) for slot in SLOTS)
    return sorted(
        rid
        for rid, v in kit.registry.items()
        if v["kind"] == "target"
        and rid in a
        and rid in b
        and (a[rid] in rule.ANSWERS) != (b[rid] in rule.ANSWERS)
    )


# ---------------------------------------------------------------------------------------------- stage steps
def stage_canary(run: Path, kit: Kit) -> dict[str, Any]:
    if stage_records(run):
        raise Refused("this run root already holds a staged wave: the canary is the first")
    return stage_wave(run, "read", [_lane_spec(kit, slot, 0, 0) for slot in SLOTS])


def stage_main(run: Path, kit: Kit, st: State) -> dict[str, Any]:
    if not st.canary_go:
        raise Refused("no canary-check GO in this run root: the canary is read and checked first")
    specs = [
        _lane_spec(kit, slot, ln, 0)
        for slot in SLOTS
        for ln in range(1, kit.shards)
        if (slot, ln, 0) not in st.lane_sid
    ]
    if not specs:
        raise Refused("every lane of both reads is already staged")
    return stage_wave(run, "read", specs)


def _merged_for_adjudication(
    st: State, rids: Sequence[str], lanes: Sequence[int]
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The registry slice and the one-label-a-control list build_adjudication_kit reads: the owed neg_topic controls
    as answering (either read answered), the pos / neg_off controls of the phase's lanes labelled so that only those
    BOTH reads agreed on are decoys."""
    kit = st.kit
    repaired = {(sl, ln) for (sl, ln, att) in st.lanes if att == 1}
    a, b = (_current(st, slot, lanes, repaired) for slot in SLOTS)
    pre = [_current(st, slot, lanes, set()) for slot in SLOTS]
    reg: dict[str, Any] = {}
    labels: list[dict[str, str]] = []
    for rid in rids:
        reg[rid] = kit.registry[rid]
        lab = next(
            (x[rid] for x in (*pre, a, b) if x.get(rid) in rule.ANSWERS),
            None,
        )
        if lab is None:
            raise Refused("an owed adjudication is not disputed")
        labels.append({"rid": rid, "label": lab})
    for rid, v in sorted(kit.registry.items()):
        if v["kind"] not in ("pos", "neg_off") or int(v["shard"]) not in lanes:
            continue
        reg[rid] = v
        if v["kind"] == "pos":
            ok = a.get(rid) in rule.ANSWERS and b.get(rid) in rule.ANSWERS
            labels.append({"rid": rid, "label": "fully" if ok else "not_at_all"})
        else:
            ok = a.get(rid) == "not_at_all" and b.get(rid) == "not_at_all"
            labels.append({"rid": rid, "label": "not_at_all" if ok else "partly"})
    return reg, labels


def pack_items() -> dict[str, Any]:
    from cal_capture import PACKS, load_pack_items
    from cal_readings import item_key

    return {item_key(p, it.id): it for p, it in load_pack_items([REPO / d for d in PACKS])}


def stage_owed(
    run: Path, kit: Kit, st: State, phase: str, items: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Stage what the phase owes next (one kind at a time, the rule's order); returns the stage records."""
    if st.canary_stopped:
        raise Refused(
            "the canary check recorded STOP: no further label is bought (card section 6 step 4)"
        )
    o = owed(st, phase)
    if o.stage_first:
        raise Refused(f"the {phase} phase's first reads are not staged (stage-canary / stage-main)")
    if o.blocking():
        raise Refused(
            f"{len(o.pending)} shards await dispatch or audit, {len(o.unclean)} unclean: nothing to stage"
        )
    out: list[dict[str, Any]] = []
    rows_by_sid = stage_rows(run)
    if o.reissue:
        specs = []
        for sid in o.reissue:
            e = st.reg[sid]
            key = "aid" if e["role"] == "adjudicate" else "rid"
            got = _parse_output(run, sid, e, False, rows_by_sid) or {}
            missing = [k for k in e["keys"] if k not in got]
            src = Path(rows_by_sid[sid]["render_path"])
            rows = [x for x in read_jsonl(src) if x[key] in set(missing)]
            spec: dict[str, Any] = {
                "slot": e.get("slot"),
                "lane": e.get("lane"),
                "attempt": e.get("attempt"),
                "of": sid,
                "of_role": e["role"],
                "keys": [x[key] for x in rows],
                "rows": rows,
            }
            if "areg" in e:
                spec["areg"] = {k: v for k, v in e["areg"].items() if k in set(missing)}
            specs.append(spec)
        roles = {s["of_role"] == "adjudicate" for s in specs}
        for is_adj in sorted(roles):
            out.append(
                stage_wave(
                    run, "reissue", [s for s in specs if (s["of_role"] == "adjudicate") == is_adj]
                )
            )
        return out
    lanes = [0] if phase == "canary" else list(range(kit.shards))
    if o.adjudicate:
        from cal_label_kit import build_adjudication_kit

        reg, labels = _merged_for_adjudication(st, o.adjudicate, lanes)
        passages = {r["rid"]: r["passage"] for recs in kit.lanes.values() for r in recs}
        n_adj = sum(1 for e in st.reg.values() if e["role"] == "adjudicate")
        rows, areg, _rep = build_adjudication_kit(
            reg,
            labels,
            items if items is not None else pack_items(),
            passages,
            seed=ADJ_SEED + n_adj,
        )
        if sorted(a["rid"] for a in areg.values() if a["role"] == "target") != sorted(o.adjudicate):
            raise Refused("the adjudication kit's targets are not the owed controls")
        spec = {"keys": [r["aid"] for r in rows], "rows": rows, "areg": areg}
        out.append(stage_wave(run, "adjudicate", [spec]))
        return out
    if o.repair:
        out.append(stage_wave(run, "repair", [_lane_spec(kit, sl, ln, 1) for sl, ln in o.repair]))
        return out
    if o.third:
        recs = [dict(kit.by_rid[rid]) for rid in o.third]
        random.Random(f"{ORDER_SEED}|third|{len(st.third_staged)}").shuffle(recs)
        out.append(stage_wave(run, "third", [{"keys": [r["rid"] for r in recs], "rows": recs}]))
        return out
    raise Refused(
        "nothing is owed: " + ("run the canary check" if phase == "canary" else "run the fold")
    )


# --------------------------------------------------------------------------------------------- canary and fold
def canary_check(run: Path, st: State) -> dict[str, Any]:
    """Card section 6 step 4, after lane 0's adjudication and any repair: lane 0 of each read not VOID after its
    repair, and the two reads' lane-0 target agreement >= CANARY_AGREE_MIN. Booleans only (no interim look)."""
    o = owed(st, "canary")
    if not o.ready:
        raise Refused(
            "the canary owes reads, re-issues, an adjudication or a repair first (status / stage-owed)"
        )
    repaired = {(sl, ln) for (sl, ln, att) in st.lanes if att == 1 and ln == 0}
    a, b = (_current(st, slot, [0], repaired) for slot in SLOTS)
    tg = [
        rid for rid, v in st.kit.registry.items() if v["kind"] == "target" and int(v["shard"]) == 0
    ]
    both = [rid for rid in tg if rid in a and rid in b]
    agree = sum(1 for rid in both if (a[rid] in rule.ANSWERS) == (b[rid] in rule.ANSWERS))
    agreement_ok = bool(both) and agree / len(both) >= rule.CANARY_AGREE_MIN
    void = {str(sl): (sl, 0) in o.void_after_repair for sl in SLOTS}
    rec = {
        "lane0_void_after_repair": void,
        "lane0_repaired": {str(sl): (sl, 0) in repaired for sl in SLOTS},
        "agreement_at_least_0.80": agreement_ok,
        "go": agreement_ok and not any(void.values()),
    }
    p = run.resolve() / "canary-check.json"
    if p.exists():
        raise Refused("the canary check is recorded once")
    excl_write(p, json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return rec


def fold_result(st: State, *, third_missing_ok: bool = False) -> dict[str, Any]:
    """The rule (rule.score at the r2 floors) over the recorded reads. Every lookup must be recorded; a third read
    may be missing only while the verdict is already FAIL (no further label is bought on a FAIL)."""
    kit = st.kit

    def read_lane(r: int, ln: int, attempt: int) -> dict[str, str]:
        key = (r + 1, ln, attempt)
        if key not in st.lanes:
            raise Refused(f"read {r + 1} lane {ln} attempt {attempt} is owed")
        return dict(st.lanes[key])

    def adjudicate(rid: str) -> str | None:
        if rid not in st.adjudicated:
            raise Refused("an adjudication is owed")
        return st.adjudicated[rid]

    missing: list[str] = []

    def third(rid: str) -> str | None:
        if rid in st.thirds:
            return st.thirds[rid]
        missing.append(rid)
        return None

    res = rule.score(
        kit.registry,
        rule.same_lane_deals(kit.registry),
        read_lane,
        adjudicate,
        third,
        shards=kit.shards,
        floors=rule.FLOORS_R2,
    )
    res["third_reads_missing"] = len(missing)
    if missing and not third_missing_ok and res["verdict"] != "FAIL":
        raise Refused(f"{len(missing)} third reads are owed")
    res["adjudicator_decoy_agreement"] = (
        round(sum(st.adj_decoys) / len(st.adj_decoys), 4) if st.adj_decoys else None
    )
    return res
