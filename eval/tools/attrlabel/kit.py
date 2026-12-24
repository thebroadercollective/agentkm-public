#!/usr/bin/env python
"""T1 LABEL KIT CLI (OI-1120; plan PLAN-ATTRNAMES-BUILD-r1.1 part B; owner R-145-15 Q3, R-145-16; D-912).

Pure pieces live in eval/tools/attrlabel/lib.py (its docstring carries the final-label table), the input record in
schema.py (the adapter over lane s145-attrkey's eval/tools/attrkey/schema.py, attrkey-schema-1: a DRAW FILE in, a
LABEL FILE out), the planted items in planted.py. The kit NEVER dispatches an
agent (LANE.05): it stages prompt FILES and lists their paths in a DISPATCH file.

A BLOCK is one labelled set run through the whole route: a step's first block, its top-up, a tuning set, or the C3
pilot lists. Each block's route (plan B1 "TWO ROUNDS OF READING"):
  stage          round 1, reads 1 and 2 (--draw: an attrkey draw file; the block is named by the draw, e.g.
                 tail1-ru-M4): the block's pairs + its planted items, each read in its own shards (other
                 unit ids, another order), planted items in a front block and a seeded inner block of every shard
  third          after reads 1 and 2 are audited: the third read of every unit whose two reads disagree (the same
                 short form); two UNSURE reads go to the panel as UNDECIDED with no third read (D-926)
  panel          after round 1 is complete: the CHECK PANEL, two fresh reads of the FULLER unit (up to 20 example
                 facts a side) of every unit round 1 left DIFFERENT or UNDECIDED, mixed one for one with units round
                 1 called SAME (fillers, seeded), so a labeller cannot tell which were flagged
  panel-third    the panel's third read on a disagreement
  filler         one more independent pair of reads (fuller unit) of every filler the panel did not call SAME
  resolve        the final labels (lib.FINAL_TABLE), the counted flag, the LABEL FILE for attrkey's scorer
                 (attrkey.schema.label_path, validated line by line, bound to the draw's sha256, its stamp under
                 counts/), and per rule the guard verdicts:
                   --rule step   the planted guards of lib.planted_guard (with --topup-block when one was read)
                   --rule c3     card field C3 (lib.c3_reading); the C3 lists are staged with ``stage --c3``
                   --rule tuning the B5 noise events of the block; with --pool-blocks (the language's other
                                 tuning blocks) the pooled events and whether the check trips (2 or more); the
                                 switch is the owner's OQ-1b
                   --rule labels the label file and counts only (a block with no guard of its own: a head block,
                                 a guard-check block)
                 Every rule writes the block's planted tuple (read, caught, planted same read, planted same counted), the shape
                 attrkey's rule.step_verdict reads; that function is the step verdict of record.
  verify-installed  the installed agent file's bytes equal the committed template's (LANE.05)

Every wave is staged under NEUTRAL names: shard ids s001, s002 ... continue across waves, and every prompt carries
the same words, so neither a path nor a prompt says whether a shard is round 1, a third read, the panel or a filler
re-read. The private map (which shard is which wave, which unit id is which pair, which units are planted) lives in
<run-root>/local-only/private/ and is never named in a prompt.

Transcript audit (LANE.04): REUSED, scripts/fa/gold/round_audit.py (check-installed / mark / audit with --root
<run-root>/local-only), ONE PASS PER SHARD named by the shard id (``mark --pass s007 --waves s007``). Every output
this kit reads goes through round_audit.require_audit first (a clean audit on the same output bytes).

All text-bearing files go under <run-root>/local-only/ only (LANE.09; xc2_kit.local_only_guard refuses a run root
whose local-only/ git could reach); counts-only files go under <run-root>/counts/.
Exit status: 0 done; 2 usage; 3 a problem (validation, audit); 4 REFUSED precondition (nothing written).
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
from collections import Counter  # noqa: E402
from collections.abc import Collection, Iterable  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

KIT_DIR = Path(__file__).resolve().parent
REPO = KIT_DIR.parents[2]
for _p in (REPO / "src", REPO / "eval" / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from attrkey import schema as AS  # noqa: E402
from gradekit import shard_budget  # noqa: E402

from attrlabel import lib as L  # noqa: E402
from attrlabel import planted as P  # noqa: E402
from attrlabel.schema import PairRecord, SchemaRefused, load_draw  # noqa: E402

RUBRIC = KIT_DIR / "rubric-attrkey-v1.txt"
AGENT_TEMPLATE = KIT_DIR / "agents" / f"{L.AGENT_TYPE}.md"
ROUND_AUDIT = REPO / "scripts" / "fa" / "gold" / "round_audit.py"
XC2_KIT = REPO / "scripts" / "xc2" / "xc2_kit.py"
OK, USAGE, PROBLEM, REFUSED = 0, 2, 3, 4
DEFAULT_SEED = "ATTRKEY/T1/v1"
C3_SIZES = {"c3_good": 40, "c3_bad_same": 30, "c3_bad_diff": 10}

#: the planted items a block carries by default, from its draw's stage (review m2, D-926). A step's FIRST READING
#: (tail1 / short_tail with head) carries 40 planted "different" and 10 planted "same", on its tail draw; its TOP-UP
#: (tail2 with head2) 40 planted "different" and NO planted "same" (controller ruling D-926); a head draw carries
#: none (it is pooled with its tail draw); the tuning round carries 15 + 15 on fit (rule.PLANTED_*_TUNE). The
#: readings mirror attrkey.schema FIRST_READING / TOPUP_READING at s145-attrkey 464a0e68f (head2 is not in the
#: schema commit this branch merged). A head draw that is its reading's only block carries them (D-930).
STAGE_PLANTED = {
    "tail1": (40, 10),
    "short_tail": (40, 10),
    "head": (0, 0),
    "tail2": (40, 0),
    "head2": (0, 0),
    "fit": (15, 15),
    "check": (0, 0),
    "guardcheck": (0, 0),
}
FIRST_READING = ("tail1", "short_tail", "head")
TOPUP_READING = ("tail2", "head2")


def stage_of(block: str) -> str | None:
    """The attrkey stage a block is named by (``tail1-ru-M4`` -> ``tail1``), or None."""
    head = block.split("-", 1)[0]
    return head if head in STAGE_PLANTED else None


#: the tail draw and the head draw of each reading (a reading's planted items ride on its tail draw)
READING_TAILS = {"head": ("tail1", "short_tail"), "head2": ("tail2",)}


def planted_defaults(
    block: str, diff: int | None, same: int | None, c3: bool, staged: Collection[str] = ()
) -> tuple[int, int]:
    """The planted counts of a block: the flags when given, else its stage's (STAGE_PLANTED). A block named by no
    stage must give both flags; a top-up never carries planted "same" items (D-926).

    A HEAD draw that is its reading's ONLY block carries the reading's planted items (D-930: attrkey's scorer pools
    planted items per reading, so a head2-only top-up with none would read NO READING): head2 then 40 / 0, head
    40 / 10. "Only block" = no tail draw of the same reading (same language and method) is staged in this run root:
    stage the tail draw BEFORE the head draw; a tail draw staged after its head draw is refused (the reading would
    carry its planted items twice). A tail draw with no new pair is still staged (a planted-only block)."""
    st = stage_of(block)
    suffix = block[len(st) :] if st is not None else ""
    for head, tails in READING_TAILS.items():
        if st in tails and f"{head}{suffix}" in staged:
            raise Refused(
                f"block {block}: its reading's head draw {head}{suffix} is already staged; stage the tail draw first"
            )
    if c3:
        d, s0 = 0, 0
    elif st is not None:
        d, s0 = STAGE_PLANTED[st]
        if st in READING_TAILS and not any(f"{t}{suffix}" in staged for t in READING_TAILS[st]):
            d, s0 = (40, 0) if st == "head2" else (40, 10)
    elif diff is None or same is None:
        raise Refused(
            f"block {block}: named by no attrkey stage; give --planted-diff and --planted-same"
        )
    else:
        d, s0 = diff, same
    d = d if diff is None else diff
    s0 = s0 if same is None else same
    if st in TOPUP_READING and s0:
        raise Refused(f"block {block}: a top-up carries no planted same items (D-926)")
    return d, s0


class Refused(RuntimeError):
    """A precondition not met: nothing written (exit 4)."""


class Problem(Refused):
    """A staged wave whose outputs cannot be read yet: an audit not clean, or an output the validator refuses. The
    message names the shard ids to move aside and re-dispatch (exit 3)."""


def _load(name: str, path: Path) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def round_audit() -> Any:
    return _load("_attrlabel_round_audit", ROUND_AUDIT)


def local_only_guard(run_root: Path, ignore_check_in: Path | None = None) -> Path:
    """REUSED from scripts/xc2/xc2_kit.py (LANE.09): refuse unless <run-root>/local-only/ cannot reach git."""
    try:
        return _load("_attrlabel_xc2_kit", XC2_KIT).local_only_guard(run_root, ignore_check_in)
    except SystemExit as e:  # the reused guard refuses by SystemExit("REFUSED: ...")
        raise Refused(str(e).removeprefix("REFUSED: ")) from None


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def read_json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def write_jsonl(p: Path, rows: list[dict[str, Any]]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


# ------------------------------------------------------------------------------------------------ state
def _priv(lo: Path) -> Path:
    return lo / "private"


def load_state(lo: Path) -> dict[str, Any]:
    p = _priv(lo) / "state.json"
    if not p.is_file():
        return {"next_shard": 1, "shards": {}, "blocks": {}}
    return read_json(p)


def save_state(lo: Path, st: dict[str, Any]) -> None:
    write_json(_priv(lo) / "state.json", st)


def units_of(lo: Path, block: str) -> dict[str, dict[str, Any]]:
    p = _priv(lo) / f"units-{block}.jsonl"
    if not p.is_file():
        raise Refused(f"block {block}: not staged")
    out: dict[str, dict[str, Any]] = {}
    for line in p.read_text(encoding="utf-8").split("\n"):
        if line.strip():
            u = json.loads(line)
            out[u["base"]] = u
    return out


def record_of(u: dict[str, Any]) -> PairRecord:
    return PairRecord.model_validate(u["record"])


def _wave_name(block: str, wave: str) -> str:
    return f"{block}:{wave}"


def stage_wave(
    lo: Path,
    st: dict[str, Any],
    block: str,
    wave: str,
    units: list[dict[str, Any]],
    *,
    panel: bool,
    seed: str,
    budget: int = L.BUDGET_BYTES,
    max_per_shard: int = L.MAX_PER_SHARD,
) -> list[str]:
    """Shards for one wave of one block: units spread round-robin over k shards (planted and other units each in
    their own seeded order), each shard ordered by lib.shard_order, its own fresh unit ids, its units / prompt files,
    one round_audit manifest named by the shard id, the byte rule's preflight (LANE.14) BEFORE the wave is recorded.
    Returns the shard ids."""
    wname = _wave_name(block, wave)
    if wname in st.get("waves", {}):
        raise Refused(f"wave {wname}: already staged")
    if not units:
        st.setdefault("waves", {})[wname] = []
        return []
    rubric_sha = sha256_file(RUBRIC)
    sample = [L.render_unit("u" + "0" * 12, record_of(u), panel).encode("utf-8") for u in units]
    fixed_est = RUBRIC.stat().st_size + 2_000
    k = max(
        math.ceil(len(units) / max_per_shard),
        math.ceil(sum(len(x) + 1 for x in sample) / max(1, budget - fixed_est)),
    )

    def okey(u: dict[str, Any]) -> str:
        return L.h(seed, "spread", wname, u["base"])

    planted = sorted((u for u in units if u["kind"] in L.PLANTED_KINDS), key=okey)
    body = sorted((u for u in units if u["kind"] not in L.PLANTED_KINDS), key=okey)
    bins: list[list[dict[str, Any]]] = [[] for _ in range(k)]
    for i, u in enumerate(planted):
        bins[i % k].append(u)
    for i, u in enumerate(body):
        bins[(i + len(planted)) % k].append(u)
    sdir, odir, mdir = lo / "shards", lo / "out", lo / "manifests"
    staged: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    n0 = int(st["next_shard"])
    for j, members in enumerate(bins):
        sid = f"s{n0 + j:03d}"
        ordered, front = L.shard_order(seed, sid, members)
        uids = [L.uid_for(seed, sid, wave, u["base"]) for u in ordered]
        if len(set(uids)) != len(uids):
            raise Refused(f"shard {sid}: two units share an id (kit defect)")
        rendered = [
            L.render_unit(uid, record_of(u), panel) for uid, u in zip(uids, ordered, strict=True)
        ]
        up, pp, op = sdir / f"{sid}.units.txt", sdir / f"{sid}.prompt.txt", odir / f"{sid}.jsonl"
        prompt = L.build_prompt(sid, len(ordered), str(RUBRIC), rubric_sha, str(up), str(op))
        encoded = [r.encode("utf-8") for r in rendered]
        at_front = set(encoded[:front])
        probs = shard_budget.preflight(
            {sid: encoded},
            lambda x, f=at_front: x in f,
            fixed=len(prompt.encode("utf-8")) + RUBRIC.stat().st_size,
            budget=budget,
            unit_cap=budget,
            min_canaries=1 if any(u["kind"] in L.PLANTED_KINDS for u in members) else 0,
        )
        if probs:
            raise Refused("; ".join(probs))
        manifest = {
            "wave": sid,
            "shards": [
                {
                    "shard_id": sid,
                    "agent": L.AGENT_TYPE,
                    "prompt_path": str(pp),
                    "render_path": str(up),
                    "output_path": str(op),
                    "rubric_path": str(RUBRIC),
                }
            ],
        }
        files = {"units": (up, "".join(rendered)), "prompt": (pp, prompt)}
        rec = {
            "block": block,
            "wave": wave,
            "panel": panel,
            "uids": dict(zip(uids, (u["base"] for u in ordered), strict=True)),
            "front": front,
        }
        staged.append((sid, {"files": files, "manifest": manifest}, rec))
    for d in (sdir, odir, mdir):
        d.mkdir(parents=True, exist_ok=True)
    sids: list[str] = []
    for sid, f, rec in staged:
        for path, text in f["files"].values():
            path.write_text(text, encoding="utf-8")
        write_json(mdir / f"{sid}.json", f["manifest"])
        rec["units_sha256"] = sha256_file(f["files"]["units"][0])
        st["shards"][sid] = rec
        sids.append(sid)
    st["next_shard"] = n0 + len(staged)
    st.setdefault("waves", {})[wname] = sids
    disp = lo / f"DISPATCH-{sids[0]}-{sids[-1]}.txt"
    disp.write_text(
        "".join(f"{sid}\t{L.AGENT_TYPE}\t{sdir / f'{sid}.prompt.txt'}\n" for sid in sids),
        encoding="utf-8",
    )
    return sids


def wave_reads(lo: Path, st: dict[str, Any], block: str, wave: str) -> dict[str, dict[str, Any]]:
    """base -> the read's record for one staged wave, every shard through round_audit.require_audit and the
    validator first. Any problem refuses the wave and names the shard ids to re-dispatch."""
    ra = round_audit()
    out: dict[str, dict[str, Any]] = {}
    probs: list[str] = []
    for sid in st.get("waves", {}).get(_wave_name(block, wave), []):
        rec = st["shards"][sid]
        try:
            ra.require_audit(lo, sid)
        except ra.AuditError as e:
            probs.append(f"{sid}: {e}")
            continue
        got, bad = L.validate_output(
            # read_bytes + decode: no universal-newline translation, so LF is the only row end (km.common.jsonl)
            L.parse_output((lo / "out" / f"{sid}.jsonl").read_bytes().decode("utf-8")),
            list(rec["uids"]),
        )
        if bad:
            probs.append(f"{sid}: " + "; ".join(bad[:5]))
            continue
        for uid, r in got.items():
            out[rec["uids"][uid]] = r
    if probs:
        raise Problem("re-dispatch: " + " | ".join(probs))
    return out


def _require_staged(st: dict[str, Any], block: str, wave: str) -> None:
    if _wave_name(block, wave) not in st.get("waves", {}):
        raise Refused(f"wave {_wave_name(block, wave)}: not staged")


# ------------------------------------------------------------------------------------------------ steps
def st_stage(
    lo: Path,
    block: str,
    lang: str,
    pairs: list[PairRecord],
    *,
    planted_diff: int,
    planted_same: int,
    seed: str,
    c3: bool = False,
    planted_diff_from: list[PairRecord] | None = None,
    planted_same_from: list[PairRecord] | None = None,
    draw: tuple[Path, str] | None = None,
) -> dict[str, Any]:
    """Round 1 of a block. ``pairs`` are the real pairs of an attrkey draw (``draw`` = its path and the sha256 of its
    exact text, so ``resolve`` can write the label file bound to it). Planted items: first the given REAL pairs
    (plan B1: "from the confirmation on, real pairs the tuning round labelled 'different' unanimously"; B4 C3:
    tuning's unanimous "same" pairs re-read as planted items), then synthetic ones (planted.draw) up to
    ``planted_diff`` / ``planted_same``; every planted item gets a fresh attrkey.schema.planted_id ("x...", counted
    per language over the run root). None may coincide with a pair of this block or a planted pair of an earlier
    block of the run root (lib.name_key)."""
    st = load_state(lo)
    if block in st["blocks"]:
        raise Refused(f"block {block}: already staged")
    if any(p.lang != lang for p in pairs):
        raise Refused(f"block {block}: a pair is not in language {lang}")
    if any(AS.is_planted_id(p.pair_id) for p in pairs):
        raise Refused("a real pair's id may not be a planted item's id")
    units: list[dict[str, Any]] = []
    taken = {L.pair_key(p) for p in pairs}
    # two REAL pairs may be the same pair after the name fold (two registry rows that differ only by ZWNJ, case or
    # digit shape, both accepted to one key): both are labelled, as C1 expects; only planted items avoid them
    real_fold_twins = len(pairs) - len(taken)
    for p in pairs:
        units.append(
            {"pair_id": p.pair_id, "kind": L.KIND_REAL, "record": p.model_dump(), "cls": None}
        )
    # every earlier block's planted items are excluded too: a planted pair is never shown in two blocks
    for b in st["blocks"]:
        for u in units_of(lo, b).values():
            if u["kind"] != L.KIND_REAL:
                taken.add(L.pair_key(record_of(u)))
    counter = st.setdefault("planted_n", {})

    def plant(rec: PairRecord, kind: str, cls: str | None, origin: str | None) -> None:
        n = int(counter.get(lang, 0))
        counter[lang] = n + 1
        pid = AS.planted_id(seed, lang, n)
        taken.add(L.pair_key(rec))
        units.append(
            {
                "pair_id": pid,
                "kind": kind,
                "record": rec.model_copy(update={"pair_id": pid}).model_dump(),
                "cls": cls,
                "origin": origin,
            }
        )

    if c3:
        for kind, (pk, n) in (
            ("c3_good", ("same", C3_SIZES["c3_good"])),
            ("c3_bad_same", ("same", C3_SIZES["c3_bad_same"])),
            ("c3_bad_diff", ("different", C3_SIZES["c3_bad_diff"])),
        ):
            for rec, c in P.draw(lang, pk, n, seed, f"{block}:{kind}", taken):
                plant(rec, kind, c.cls, None)
    for kind, pk, n, given in (
        (L.KIND_PLANTED_DIFF, "different", planted_diff, planted_diff_from or []),
        (L.KIND_PLANTED_SAME, "same", planted_same, planted_same_from or []),
    ):
        if len(given) > n:
            raise Refused(f"block {block}: {len(given)} real {kind} items given for {n} places")
        for g in given:
            if g.lang != lang or L.pair_key(g) in taken:
                raise Refused(
                    f"block {block}: a real {kind} item is in another language or already shown"
                )
            plant(g, kind, None, g.pair_id)
        if n - len(given):
            for rec, c in P.draw(lang, pk, n - len(given), seed, f"{block}:{kind}", taken):
                plant(rec, kind, c.cls, None)
    for u in units:
        u["base"] = L.h(seed, "base", block, u["pair_id"])[:16]
        u["block"] = block
        u["lang"] = lang
    write_jsonl(_priv(lo) / f"units-{block}.jsonl", units)
    st["blocks"][block] = {
        "lang": lang,
        "seed": seed,
        "c3": c3,
        "draw": None if draw is None else {"path": str(draw[0]), "sha256": draw[1]},
    }
    s1 = stage_wave(lo, st, block, "r1.1", units, panel=False, seed=seed)
    s2 = stage_wave(lo, st, block, "r1.2", units, panel=False, seed=seed)
    save_state(lo, st)
    kinds = Counter(u["kind"] for u in units)
    classes = planted_class_counts(units)
    # the block's drawn class mix, counts only, beside the run root's other stamps (review r2-m3, D-934): the card
    # states the actual mix its measured catch was read on
    write_json(
        lo.parent / "counts" / f"stage-{block}.json",
        {
            "block": block,
            "lang": lang,
            "kinds": dict(sorted(kinds.items())),
            "planted_classes": classes,
        },
    )
    return {
        "block": block,
        "lang": lang,
        "units": len(units),
        "kinds": dict(sorted(kinds.items())),
        "planted_classes": classes,
        "real_fold_twins": real_fold_twins,
        "read1_shards": s1,
        "read2_shards": s2,
    }


def planted_class_counts(units: Iterable[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """kind -> intended class -> count, for every planted kind of a block (a real planted item's class: "real")."""
    out: dict[str, Counter[str]] = {}
    for u in units:
        if u["kind"] != L.KIND_REAL:
            out.setdefault(u["kind"], Counter())[
                u["cls"] or ("real" if u.get("origin") else "none")
            ] += 1
    return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


def round1(lo: Path, st: dict[str, Any], block: str, need_third: bool = False) -> dict[str, str]:
    a = wave_reads(lo, st, block, "r1.1")
    b = wave_reads(lo, st, block, "r1.2")
    units = units_of(lo, block)
    if set(a) != set(units) or set(b) != set(units):
        raise Refused(f"block {block}: round 1 does not cover every unit")
    owed = [x for x in units if L.needs_third(a[x]["label"], b[x]["label"], first_round=True)]
    if need_third:
        return {x: "" for x in owed}
    _require_staged(st, block, "r1.3")
    c = wave_reads(lo, st, block, "r1.3") if owed else {}
    if set(c) != set(owed):
        raise Refused(f"block {block}: the third read does not cover the units owed one")
    return {
        x: L.consolidate(
            a[x]["label"], b[x]["label"], c[x]["label"] if x in c else None, first_round=True
        )
        for x in units
    }


def st_third(lo: Path, block: str) -> dict[str, Any]:
    st = load_state(lo)
    owed = round1(lo, st, block, need_third=True)
    units = units_of(lo, block)
    seed = st["blocks"][block]["seed"]
    sids = stage_wave(
        lo, st, block, "r1.3", [units[x] for x in sorted(owed)], panel=False, seed=seed
    )
    save_state(lo, st)
    return {"block": block, "third_units": len(owed), "shards": sids}


def panel_plan(lo: Path, st: dict[str, Any], block: str) -> tuple[list[str], list[str]]:
    """(flagged, fillers): every unit round 1 left DIFFERENT or UNDECIDED, and as many round-1 SAME units in a
    seeded order (all of them when there are fewer), so a panel shard mixes them one for one."""
    r1 = round1(lo, st, block)
    seed = st["blocks"][block]["seed"]
    flagged = sorted(x for x, v in r1.items() if v != L.SAME)
    same = sorted(
        (x for x, v in r1.items() if v == L.SAME), key=lambda x: L.h(seed, "filler", block, x)
    )
    return flagged, sorted(same[: len(flagged)])


def st_panel(lo: Path, block: str) -> dict[str, Any]:
    st = load_state(lo)
    flagged, fillers = panel_plan(lo, st, block)
    units = units_of(lo, block)
    seed = st["blocks"][block]["seed"]
    chosen = [units[x] for x in [*flagged, *fillers]]
    s1 = stage_wave(lo, st, block, "p.1", chosen, panel=True, seed=seed)
    s2 = stage_wave(lo, st, block, "p.2", chosen, panel=True, seed=seed)
    st["blocks"][block]["panel"] = {"flagged": flagged, "fillers": fillers}
    save_state(lo, st)
    return {
        "block": block,
        "flagged": len(flagged),
        "fillers": len(fillers),
        "read1_shards": s1,
        "read2_shards": s2,
    }


def panel_results(
    lo: Path, st: dict[str, Any], block: str, need_third: bool = False
) -> dict[str, str]:
    plan = st["blocks"][block].get("panel")
    if plan is None:
        raise Refused(f"block {block}: no panel staged")
    chosen = [*plan["flagged"], *plan["fillers"]]
    if not chosen:
        return {}
    a = wave_reads(lo, st, block, "p.1")
    b = wave_reads(lo, st, block, "p.2")
    if set(a) != set(chosen) or set(b) != set(chosen):
        raise Refused(f"block {block}: the panel does not cover every chosen unit")
    owed = [x for x in chosen if L.needs_third(a[x]["label"], b[x]["label"], first_round=False)]
    if need_third:
        return {x: "" for x in owed}
    _require_staged(st, block, "p.3")
    c = wave_reads(lo, st, block, "p.3") if owed else {}
    if set(c) != set(owed):
        raise Refused(f"block {block}: the panel's third read does not cover the units owed one")
    return {
        x: L.consolidate(
            a[x]["label"], b[x]["label"], c[x]["label"] if x in c else None, first_round=False
        )
        for x in chosen
    }


def st_panel_third(lo: Path, block: str) -> dict[str, Any]:
    st = load_state(lo)
    owed = panel_results(lo, st, block, need_third=True)
    units = units_of(lo, block)
    sids = stage_wave(
        lo,
        st,
        block,
        "p.3",
        [units[x] for x in sorted(owed)],
        panel=True,
        seed=st["blocks"][block]["seed"],
    )
    save_state(lo, st)
    return {"block": block, "third_units": len(owed), "shards": sids}


def st_filler(lo: Path, block: str) -> dict[str, Any]:
    st = load_state(lo)
    pr = panel_results(lo, st, block)
    plan = st["blocks"][block]["panel"]
    owed = sorted(x for x in plan["fillers"] if pr[x] != L.SAME)
    units = units_of(lo, block)
    seed = st["blocks"][block]["seed"]
    s1 = stage_wave(lo, st, block, "f.1", [units[x] for x in owed], panel=True, seed=seed)
    s2 = stage_wave(lo, st, block, "f.2", [units[x] for x in owed], panel=True, seed=seed)
    save_state(lo, st)
    return {"block": block, "filler_rereads": len(owed), "read1_shards": s1, "read2_shards": s2}


def finals(lo: Path, block: str) -> list[dict[str, Any]]:
    """Every unit of the block with its final label and counted flag (lib.FINAL_TABLE / lib.filler_final)."""
    st = load_state(lo)
    r1 = round1(lo, st, block)
    flagged = {x for x, v in r1.items() if v != L.SAME}
    pr = panel_results(lo, st, block) if flagged else {}
    plan = st["blocks"][block].get("panel") or {"flagged": [], "fillers": []}
    if set(plan["flagged"]) != flagged:
        raise Refused(f"block {block}: the staged panel does not match round 1 (re-stage)")
    fillers = set(plan["fillers"])
    owed_f = sorted(x for x in fillers if pr.get(x) != L.SAME)
    f1: dict[str, dict[str, Any]] = {}
    f2: dict[str, dict[str, Any]] = {}
    if owed_f:
        _require_staged(st, block, "f.1")
        f1, f2 = wave_reads(lo, st, block, "f.1"), wave_reads(lo, st, block, "f.2")
        if set(f1) != set(owed_f) or set(f2) != set(owed_f):
            raise Refused(f"block {block}: the filler re-reads do not cover every filler owed them")
    classes, reads = _read_stats(lo, st, block)
    in_panel = set(plan["flagged"]) | fillers
    out: list[dict[str, Any]] = []
    for base, u in sorted(units_of(lo, block).items()):
        if base in fillers:
            fin = L.filler_final(
                pr[base], (f1[base]["label"], f2[base]["label"]) if base in f1 else None
            )
        else:
            fin = L.final_label(r1[base], pr.get(base))
        out.append(
            {
                "pair_id": u["pair_id"],
                "lang": u["lang"],
                "kind": u["kind"],
                "origin": u.get("origin"),
                "intended_class": u["cls"],
                "round1": r1[base],
                "in_panel": base in in_panel,
                "panel": pr.get(base),
                "filler": base in fillers,
                "final": fin,
                "counted": L.counted(fin),
                "classes": classes.get(base, []),
                "reads": reads[base],
            }
        )
    return out


def _read_stats(
    lo: Path, st: dict[str, Any], block: str
) -> tuple[dict[str, list[str]], Counter[str]]:
    """(base -> every class a read of this block gave it, for the C1 attribution of counted pairs (plan B4);
    base -> how many reads it took in all)."""
    out: dict[str, list[str]] = {}
    reads: Counter[str] = Counter()
    for w in ("r1.1", "r1.2", "r1.3", "p.1", "p.2", "p.3", "f.1", "f.2"):
        if _wave_name(block, w) not in st.get("waves", {}):
            continue
        for base, r in wave_reads(lo, st, block, w).items():
            reads[base] += 1
            if r["class"]:
                out.setdefault(base, []).append(r["class"])
    return out, reads


#: the kit's planted kinds as attrkey.schema's ``planted`` value (the known answer)
PLANTED_ANSWER = {
    L.KIND_REAL: None,
    L.KIND_PLANTED_DIFF: AS.PLANTED_DIFFERENT,
    L.KIND_PLANTED_SAME: AS.PLANTED_SAME,
    "c3_good": AS.PLANTED_SAME,
    "c3_bad_same": AS.PLANTED_SAME,
    "c3_bad_diff": AS.PLANTED_DIFFERENT,
}


def label_line(row: dict[str, Any]) -> dict[str, Any]:
    """One finals row as an attrkey.schema LABEL line (LABEL_KEYS, in order). ``class`` on a final "different" is
    the class most of its DIFFERENT reads gave, a tie broken by the rubric's class order."""
    final = row["final"].lower()
    cls = None
    if final == AS.FINAL_DIFFERENT:
        votes = Counter(row["classes"])
        cls = max(AS.DIFFERENT_CLASSES, key=lambda c: (votes[c], -AS.DIFFERENT_CLASSES.index(c)))
    rec = {
        "pair_id": row["pair_id"],
        "lang": row["lang"],
        "final": final,
        "class": cls,
        "planted": PLANTED_ANSWER[row["kind"]],
        "first_round": row["round1"].lower(),
        "panel": row["in_panel"],
        "filler": row["filler"],
        "reads": row["reads"],
    }
    AS.validate_label_line(rec)
    return rec


def write_labels(
    lo: Path, counts_dir: Path, block: str, rows: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The LABEL FILE of a block staged from an attrkey draw, at attrkey.schema.label_path under the run root, its
    stamp (counts and hashes only) at counts/labels-<block>.json. Refuses when the draw file moved since staging
    or the labels do not cover it (attrkey.schema.check_labels_cover_draw). None for a block with no draw (C3)."""
    d = load_state(lo)["blocks"][block].get("draw")
    if d is None:
        return None
    draw_text = Path(d["path"]).read_text(encoding="utf-8")
    if AS.sha256_text(draw_text) != d["sha256"]:
        raise Refused(f"block {block}: the draw file moved since it was staged")
    text = AS.lines_text(label_line(r) for r in rows)
    try:
        AS.check_labels_cover_draw(draw_text, text)
        stamp = AS.label_stamp(
            block,
            d["sha256"],
            text,
            extra={"planted_classes": planted_class_counts(units_of(lo, block).values())},
        )
    except AS.SchemaError as e:
        raise Refused(f"block {block}: {e}") from None
    lp = lo.parent / AS.label_path(block)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(text, encoding="utf-8")
    write_json(counts_dir / f"labels-{block}.json", stamp)
    return stamp


def _counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, dict[str, int]] = {}
    for r in rows:
        d = by.setdefault(
            r["kind"], {"n": 0, "counted": 0, "SAME": 0, "DIFFERENT": 0, "UNDECIDED": 0}
        )
        d["n"] += 1
        d["counted"] += int(r["counted"])
        d[r["final"]] += 1
    return dict(sorted(by.items()))


def _planted(k: dict[str, Any]) -> L.Planted:
    pd = k.get(L.KIND_PLANTED_DIFF, {"n": 0, "counted": 0})
    ps = k.get(L.KIND_PLANTED_SAME, {"n": 0, "counted": 0})
    return (pd["n"], pd["counted"], ps["n"], ps["counted"])


def st_resolve(
    lo: Path,
    counts_dir: Path,
    block: str,
    rule: str,
    topup: str | list[str] | None,
    pool: list[str] | None = None,
    with_blocks: list[str] | None = None,
) -> dict[str, Any]:
    """Final labels, the label file and the rule's reading. ``--rule step`` pools the planted items of a READING over
    its blocks as attrkey's scorer does (scorer.planted over FIRST_READING / TOPUP_READING): the first reading is
    ``block`` plus ``with_blocks``, the top-up reading the ``topup`` blocks."""
    rows = finals(lo, block)
    write_jsonl(_priv(lo) / f"finals-{block}.jsonl", rows)
    stamp = write_labels(lo, counts_dir, block, rows)
    out: dict[str, Any] = {"block": block, "rule": rule, "by_kind": _counts(rows)}
    if stamp is not None:
        out["label_file_sha256"] = stamp["sha256"]
    k = out["by_kind"]
    out["planted"] = _planted(k)
    out["planted_same_read"] = k.get(L.KIND_PLANTED_SAME, {"n": 0})["n"]
    if rule == "step":

        def reading(blocks: list[str]) -> tuple[L.Planted, int, list[dict[str, Any]]]:
            kinds: list[dict[str, Any]] = []
            for b in blocks:
                if b == block:
                    kinds.append(k)
                    continue
                brows = finals(lo, b)
                write_jsonl(_priv(lo) / f"finals-{b}.jsonl", brows)
                write_labels(lo, counts_dir, b, brows)
                kinds.append(_counts(brows))
            pl = [_planted(x) for x in kinds]
            pooled = (
                sum(p[0] for p in pl),
                sum(p[1] for p in pl),
                sum(p[2] for p in pl),
                sum(p[3] for p in pl),
            )
            return (
                pooled,
                pooled[2],
                [{"block": b, "by_kind": x} for b, x in zip(blocks, kinds, strict=True)],
            )

        tops = [topup] if isinstance(topup, str) else list(topup or [])
        p1, sr1, parts1 = reading([block, *(with_blocks or [])])
        out["first_reading"] = {"blocks": parts1, "planted": list(p1), "planted_same_read": sr1}
        p2: L.Planted | None = None
        if tops:
            p2, sr2, parts2 = reading(tops)
            out["topup_reading"] = {"blocks": parts2, "planted": list(p2), "planted_same_read": sr2}
        out["guard"] = L.planted_guard(p1, p2)
        # review m6 / D-937 m4: the planted "same" items READ are the tuple's third slot; fewer than 10 in the first
        # reading is NO READING in the guard, as in attrkey's rule.step_verdict (the verdict of record)
        out["guard"]["planted_same_read"] = sr1
        out["guard"]["same_read_short"] = sr1 < L.PLANTED_SAME_PER_STEP
        out["planted"] = list(out["planted"])
    elif rule == "c3":
        good = k.get("c3_good", {"n": 0, "counted": 0})
        bad_n = sum(k.get(x, {"n": 0})["n"] for x in ("c3_bad_same", "c3_bad_diff"))
        bad_c = sum(k.get(x, {"counted": 0})["counted"] for x in ("c3_bad_same", "c3_bad_diff"))
        out["c3"] = L.c3_reading(good["counted"], good["n"], bad_c, bad_n)
        bd = k.get("c3_bad_diff", {"n": 0, "counted": 0})
        out["planted_catch"] = {"n": bd["n"], "caught": bd["counted"]}
        out["planted"] = list(out["planted"])
    elif rule == "tuning":
        # B5: a language's tuning round (its fit, check and guard-check blocks) with 2 or more events trips the
        # noise check; a block alone is only a part of the round, so the trip is read over --pool-blocks
        def events_of(rws: list[dict[str, Any]]) -> int:
            return sum(
                1
                for r in rws
                if (r["kind"] == L.KIND_REAL and r["final"] == L.UNDECIDED)
                or (r["kind"] == L.KIND_PLANTED_SAME and r["counted"])
            )

        ev = events_of(rows)
        out["noise"] = {"events": ev}
        if pool:
            total = ev
            for b in pool:
                if (
                    load_state(lo)["blocks"].get(b, {}).get("lang")
                    != load_state(lo)["blocks"][block]["lang"]
                ):
                    raise Refused(f"pool block {b}: not a staged block of this language")
                total += events_of(finals(lo, b))
            out["noise"].update(
                {
                    "pooled_blocks": [block, *pool],
                    "pooled_events": total,
                    "trips_b5_check": total >= 2,
                }
            )
        pd = k.get(L.KIND_PLANTED_DIFF, {"n": 0, "counted": 0})
        out["planted_catch"] = {"n": pd["n"], "caught": pd["counted"]}
        out["planted"] = list(out["planted"])
    elif rule == "labels":
        # a block with no guard of its own (e.g. a head block read beside its step, a guard-check block): the label
        # file and the counts only; its planted figures, if any, are in "planted"
        out["planted"] = list(out["planted"])
    else:
        raise Refused(f"unknown rule {rule}")
    write_json(counts_dir / f"resolve-{block}.json", out)
    return out


def st_verify_installed(agents_dir: Path) -> dict[str, Any]:
    inst = agents_dir / f"{L.AGENT_TYPE}.md"
    if not inst.is_file():
        raise Refused(f"{L.AGENT_TYPE} is not installed under {agents_dir}")
    a, b = sha256_file(inst), sha256_file(AGENT_TEMPLATE)
    if a != b:
        raise Refused(f"installed {L.AGENT_TYPE} sha256 {a} != template {b}")
    return {"agent": L.AGENT_TYPE, "sha256": a}


# ------------------------------------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--run-root", type=Path, required=True)
        p.add_argument("--ignore-check-in", type=Path, default=None)
        p.add_argument("--block", required=True)

    s = sub.add_parser("stage")
    common(s)
    s.add_argument("--lang", required=True, choices=("ru", "zh", "fa"))
    s.add_argument(
        "--draw", type=Path, default=None, help="the attrkey draw file (attrkey.schema.draw_path)"
    )
    s.add_argument("--planted-diff", type=int, default=None, help="default: from the draw's stage")
    s.add_argument("--planted-same", type=int, default=None, help="default: from the draw's stage")
    s.add_argument("--seed", default=DEFAULT_SEED)
    s.add_argument(
        "--c3", action="store_true", help="stage the C3 lists (no --draw, no planted items)"
    )
    s.add_argument(
        "--planted-diff-from",
        type=Path,
        default=None,
        help="a draw-format file of real pairs planted as known-different",
    )
    s.add_argument(
        "--planted-same-from",
        type=Path,
        default=None,
        help="a draw-format file of real pairs planted as known-same",
    )
    for name in ("third", "panel", "panel-third", "filler"):
        common(sub.add_parser(name))
    r = sub.add_parser("resolve")
    common(r)
    r.add_argument("--rule", required=True, choices=("step", "c3", "tuning", "labels"))
    r.add_argument(
        "--pool-blocks",
        default="",
        help="tuning: the language's other tuning blocks, comma-separated",
    )
    r.add_argument(
        "--topup-block", default="", help="step: the top-up reading's blocks, comma-separated"
    )
    r.add_argument(
        "--with-blocks",
        default="",
        help="step: the first reading's other blocks (its head draw), comma-separated",
    )
    r.add_argument("--counts-dir", type=Path, default=None)
    v = sub.add_parser("verify-installed")
    v.add_argument("--agents-dir", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "verify-installed":
            res = st_verify_installed(a.agents_dir)
        else:
            lo = local_only_guard(a.run_root.resolve(), a.ignore_check_in)
            if a.cmd == "stage":
                if a.c3 and (a.draw is not None or a.planted_diff or a.planted_same):
                    raise Refused(
                        "--c3 stages the C3 lists alone: no --draw, --planted-diff 0 --planted-same 0"
                    )
                pairs: list[PairRecord] = []
                draw: tuple[Path, str] | None = None
                if a.draw is not None:
                    if a.draw.name != f"{a.block}.jsonl":
                        raise Refused(
                            "the draw file must be named <block>.jsonl (attrkey.schema.draw_path): the label "
                            "file's path is derived from the block"
                        )
                    pairs, text = load_draw(a.draw, a.block)
                    draw = (a.draw.resolve(), AS.sha256_text(text))
                pdiff, psame = planted_defaults(
                    a.block, a.planted_diff, a.planted_same, a.c3, load_state(lo)["blocks"]
                )
                res = st_stage(
                    lo,
                    a.block,
                    a.lang,
                    pairs,
                    planted_diff=pdiff,
                    planted_same=psame,
                    seed=a.seed,
                    c3=a.c3,
                    planted_diff_from=None
                    if a.planted_diff_from is None
                    else load_draw(a.planted_diff_from, "planted-diff-from")[0],
                    planted_same_from=None
                    if a.planted_same_from is None
                    else load_draw(a.planted_same_from, "planted-same-from")[0],
                    draw=draw,
                )
            elif a.cmd == "third":
                res = st_third(lo, a.block)
            elif a.cmd == "panel":
                res = st_panel(lo, a.block)
            elif a.cmd == "panel-third":
                res = st_panel_third(lo, a.block)
            elif a.cmd == "filler":
                res = st_filler(lo, a.block)
            else:
                res = st_resolve(
                    lo,
                    a.counts_dir or a.run_root.resolve() / "counts",
                    a.block,
                    a.rule,
                    [b for b in a.topup_block.split(",") if b] or None,
                    [b for b in a.pool_blocks.split(",") if b],
                    [b for b in a.with_blocks.split(",") if b],
                )
    except Problem as e:
        print(f"PROBLEM: {e}", flush=True)
        return PROBLEM
    except (Refused, L.KitRefused, SchemaRefused, shard_budget.BudgetRefused) as e:
        print(f"REFUSED: {e}", flush=True)
        return REFUSED
    print(json.dumps(res, sort_keys=True, ensure_ascii=True), flush=True)
    return OK


if __name__ == "__main__":
    raise SystemExit(main())
