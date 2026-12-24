"""The S1 FOLD: reader outputs -> the rows card-s1/s1_rule.py reads (card sections 4 and 5), and what the round
still owes before it can be folded.

DISPOSITIONS (card section 4; EVAL.33), the same words:
  a read with no grade (the reader returned none, the record does not parse, the label id is unknown or written
    twice) -> the pair is re-issued ONCE to a fresh reader, in the same read slot;
  NO GRADE AFTER THE RE-ISSUE ("settled without a grade") -> relevant = None: the rule leaves the pair out of every
    line and counts it. This holds whenever read 1 or read 2 has no grade after its re-issue, even if the other read
    has one, and whenever a split pair's third read has none;
  reads 1 and 2 agree on relevant / not relevant -> that label; they split -> a third fresh read decides;
  a grade-0 read carrying the kit's `defect` field is a grade-0 read (not relevant); such reads are counted;
  a refused quote (card-s1/s1_quote.py) -> the read is flagged quote_unverified and counted by lane, passage language
    and grade; it NEVER drops and NEVER changes a grade. A lane with more than 1 flagged read in 10 gets its
    transcript audited before the fold: the fold refuses until the controller names the lane as audited;
  a planted passage -> never scored. A lane that catches under 0.70 of its planted passages leaves kit_ok FALSE: the
    rule then returns NO READING (instrument). Its REPAIR (card section 6: the kit's rescue, one shard, outside the
    spend approval, so asked first) is `stage_rescue`: the lane is re-read once, whole, by a fresh reader and its
    reads are dropped. Nothing rescues a lane on its own; a rescue lane under the floor leaves kit_ok false;
  a row without a language-pair class, or one pair with two classes, labels or strata -> the rule refuses the fold.

agreement = the share of twice-read pairs (all classes, all strata; planted passages apart) on which reads 1 and 2
agree on relevant / not relevant. kit_ok = every counted lane caught its planted passages at or above the floor.

NO INTERIM LOOK. The fold refuses while any read is owed, `score` refuses unless the fold covers every pair of the
set manifests it was given, and a ledger allows: the FIRST SCORING; ONE scoring after a repair, in the whole run,
and only where the scoring before it read NO READING (instrument) on the planted-passage floor ALONE (the rescue is
the one repair a run root can hold; a second NO READING of that kind ends S1, as C0 has it); ONE re-scoring after the
owner's answer on the blocks, over blocks the standing scoring NAMED; never anything else. The repair of an agreement
guard (the same pairs, two fresh readers, after a rubric clarification) is a new revision of the card and a new tag:
it runs in a NEW run root with an empty ledger, never here. The label canary's lines are printed without any set
mark."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import labels, pins, stagekit
from .pins import Refused

QUOTE_AUDIT_SHARE = 0.10
ISSUE_ORDER = {"0": 0, "k": 0, "1": 1}


def parse_output(path: Path, registry_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One shard's output. Returns {reads {label_id: record}, counts}. A line that is not one well-formed record of
    this shard gives no grade to anything; a label id written twice loses its grade."""
    want = {r["label_id"] for r in registry_rows}
    counts: Counter[str] = Counter()
    seen: dict[str, dict[str, Any] | None] = {}
    text = path.read_text(
        encoding="utf-8-sig", errors="replace"
    )  # a leading byte-order mark costs no record
    for ln in text.split("\n"):
        if not ln.strip():
            continue
        try:
            rec = json.loads(ln)
        except json.JSONDecodeError:
            counts["line does not parse"] += 1
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("label_id"), str):
            counts["not a record"] += 1
            continue
        lid = rec["label_id"]
        if lid not in want:
            counts["unknown label id"] += 1
            continue
        if lid in seen:
            counts["label id written twice"] += 1
            seen[lid] = None
            continue
        g = rec.get("grade")
        if isinstance(g, bool) or not isinstance(g, int) or g not in (0, 1, 2, 3):
            counts["no valid grade"] += 1
            seen[lid] = None
            continue
        seen[lid] = rec
    reads = {lid: rec for lid, rec in seen.items() if rec is not None}
    counts["records wanted"] = len(want)
    counts["graded"] = len(reads)
    counts["no grade"] = len(want) - len(reads)
    return {"reads": reads, "counts": counts}


def collect(run: Path, *, audited: bool = True) -> dict[str, Any]:
    """Every reader wave of a run: its lanes, their reads, their planted catch. ``audited``: require each read
    shard's transcript audit on the same output bytes (always on outside a test)."""
    run = run.resolve()
    lanes: dict[str, dict[str, Any]] = {}
    for reg in labels.registries(run):
        stage = json.loads((run / "stage" / f"{reg['wave']}.json").read_text(encoding="utf-8"))
        outs = {s["shard_id"]: Path(s["output_path"]) for s in stage["shards"]}
        for sid, rows in reg["shards"].items():
            lane: dict[str, Any] = {
                "wave": reg["wave"],
                "slot": reg["slot"],
                "issue": reg["issue"],
                "rescue_of": reg.get("rescue_of"),
                "scope": reg["scope"],
                "rows": rows,
                "pending": not outs[sid].is_file(),
                "reads": {},
                "counts": Counter(),
            }
            if not lane["pending"]:
                if audited:
                    stagekit.require_audit(run, sid)
                lane.update(parse_output(outs[sid], rows))
                planted = [r for r in rows if r["planted"]]
                caught = sum(
                    1
                    for r in planted
                    if r["label_id"] in lane["reads"] and lane["reads"][r["label_id"]]["grade"] < 2
                )
                lane["planted"], lane["caught"] = len(planted), caught
                lane["catch"] = caught / len(planted) if planted else None
            lanes[sid] = lane
    rescued_by = {ln["rescue_of"]: sid for sid, ln in lanes.items() if ln["rescue_of"]}
    for sid, ln in lanes.items():
        ln["superseded"] = sid in rescued_by and not lanes[rescued_by[sid]]["pending"]
        ln["under_floor"] = (
            not ln["pending"]
            and ln.get("catch") is not None
            and ln["planted"] >= labels.MIN_PLANTED
            and ln["catch"] < labels.PLANTED_FLOOR
        )
    return {"lanes": lanes, "rescued_by": rescued_by}


def slot_reads(col: Mapping[str, Any]) -> dict[tuple[str, str, int], dict[str, Any]]:
    """{(qid, pid, slot): {grade, record, lane, issues}}: the standing read of each pair in each slot. A re-issue's
    grade stands only where the first issue gave none; a superseded lane gives nothing."""
    best: dict[tuple[str, str, int], dict[str, Any]] = {}
    order = sorted(col["lanes"].items(), key=lambda kv: (ISSUE_ORDER[kv[1]["issue"]], kv[0]))
    for sid, ln in order:
        if ln["superseded"] or ln["pending"]:
            continue
        for row in ln["rows"]:
            if row["planted"]:
                continue
            key = (row["qid"], row["pid"], ln["slot"])
            cur = best.setdefault(
                key, {"grade": None, "record": None, "lane": None, "issues": set()}
            )
            cur["issues"].add(ln["issue"])
            rec = ln["reads"].get(row["label_id"])
            if cur["grade"] is None and rec is not None:
                cur.update(grade=rec["grade"], record=rec, lane=sid)
    return best


def owed(col: Mapping[str, Any], pairs: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """What the round still owes for ``pairs`` before it can be folded: shards awaited, reads to re-issue (by slot),
    pairs to read a third time, pairs never staged. Also listed, NOT owed: the lanes under the planted floor that no
    rescue has re-read (``under_floor``): they make kit_ok false, and their rescue is a repair that is asked first."""
    lanes = col["lanes"]
    reads = slot_reads(col)
    staged = {
        (r["qid"], r["pid"], ln["slot"])
        for ln in lanes.values()
        for r in ln["rows"]
        if not r["planted"]
    }
    awaiting = sorted(sid for sid, ln in lanes.items() if ln["pending"])
    under_floor = sorted(
        sid
        for sid, ln in lanes.items()
        if ln["under_floor"] and ln["rescue_of"] is None and sid not in col["rescued_by"]
    )
    reissue: dict[int, list[tuple[str, str]]] = {1: [], 2: [], 3: []}
    third: list[tuple[str, str]] = []
    unstaged: list[tuple[str, str]] = []
    for q, p in pairs:
        if (q, p, 1) not in staged or (q, p, 2) not in staged:
            unstaged.append((q, p))
            continue
        r1, r2, r3 = reads.get((q, p, 1)), reads.get((q, p, 2)), reads.get((q, p, 3))
        for slot, r in ((1, r1), (2, r2)):
            if r is not None and r["grade"] is None and "1" not in r["issues"]:
                reissue[slot].append((q, p))
        if r1 and r2 and r1["grade"] is not None and r2["grade"] is not None:
            if (r1["grade"] >= 2) != (r2["grade"] >= 2):
                if (q, p, 3) not in staged:
                    third.append((q, p))
                elif r3 is not None and r3["grade"] is None and "1" not in r3["issues"]:
                    reissue[3].append((q, p))
    return {
        "awaiting": awaiting,
        "under_floor": under_floor,
        "reissue": {k: v for k, v in reissue.items() if v},
        "third": third,
        "unstaged": unstaged,
        "complete": not (awaiting or third or unstaged or any(reissue.values())),
    }


def stage_owed(
    run: Path,
    items: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Sequence[str]],
    col: Mapping[str, Any],
    set_manifests: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Stage the re-issues and third reads `owed` lists (never a first read: `stage_reads` does those; never a
    rescue: `stage_rescue`). One wave per kind, slot and scope. ``set_manifests``: the sha256 of the set manifests
    the items came from, recorded in each stage record for the meter."""
    pairs = [(i["qid"], i["pid"]) for i in items]
    scope_of = {(i["qid"], i["pid"]): i["scope"] for i in items}
    need = owed(col, pairs)
    if need["awaiting"]:
        raise Refused(
            f"{len(need['awaiting'])} staged shards have no output yet: collect them first"
        )
    out: list[dict[str, Any]] = []
    reads = slot_reads(col)

    def scope_for(pair: tuple[str, str]) -> str:
        # a read that a rescue lane gave makes what follows from it part of THE REPAIR: outside the approval
        from_rescue = any(
            "k" in reads[(*pair, sl)]["issues"] for sl in (1, 2) if (*pair, sl) in reads
        )
        return "repair" if from_rescue else scope_of[pair]

    def go(slot: int, issue: str, some: Sequence[tuple[str, str]]) -> None:
        for scope in dict.fromkeys(scope_for(p) for p in some):
            part = [p for p in some if scope_for(p) == scope]
            out.append(
                labels.stage_wave(
                    run,
                    slot,
                    issue,
                    labels.units_of(part, items),
                    items,
                    docs,
                    scope,
                    set_manifests=set_manifests,
                )
            )

    for slot, some in need["reissue"].items():
        go(slot, "1", some)
    if need["third"]:
        go(3, "0", need["third"])
    return out


def stage_rescue(
    run: Path,
    items: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Sequence[str]],
    col: Mapping[str, Any],
    set_manifests: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """THE REPAIR of a kit_ok guard: each lane under the planted floor that no rescue has re-read is staged once more,
    whole, for a fresh reader. Its shards carry scope "repair": the spend meter never counts them inside the planned
    approval."""
    pairs = [(i["qid"], i["pid"]) for i in items]
    need = owed(col, pairs)
    if need["awaiting"]:
        raise Refused(
            f"{len(need['awaiting'])} staged shards have no output yet: collect them first"
        )
    if not need["under_floor"]:
        raise Refused("no lane is under the planted floor: nothing to rescue")
    out = []
    for sid in need["under_floor"]:
        ln = col["lanes"][sid]
        some = [(r["qid"], r["pid"]) for r in ln["rows"] if not r["planted"]]
        out.append(
            labels.stage_wave(
                run,
                ln["slot"],
                "k",
                labels.units_of(some, items),
                items,
                docs,
                "repair",
                rescue_of=sid,
                set_manifests=set_manifests,
            )
        )
    return out


def fold(
    items: Sequence[Mapping[str, Any]],
    col: Mapping[str, Any],
    *,
    quote_audited: Sequence[str] = (),
) -> dict[str, Any]:
    """The settled label of every pair of ``items``. Refuses while a read is owed. Returns {rows (for s1_rule),
    detail (local-only), agreement, kit_ok, counts, lines}."""
    quote = pins.quote()
    pairs = [(i["qid"], i["pid"]) for i in items]
    need = owed(col, pairs)
    if not need["complete"]:
        raise Refused(
            "the round is not complete (no partial fold, no interim look): "
            f"awaiting {len(need['awaiting'])} shards, "
            f"{sum(len(v) for v in need['reissue'].values())} reads to re-issue, {len(need['third'])} third reads, "
            f"{len(need['unstaged'])} pairs never staged"
        )
    reads = slot_reads(col)
    lanes = col["lanes"]
    counted = {sid: ln for sid, ln in lanes.items() if not ln["superseded"]}
    judged = {sid: ln for sid, ln in counted.items() if ln["planted"] >= labels.MIN_PLANTED}
    kit_ok = bool(judged) and all(ln["catch"] >= labels.PLANTED_FLOOR for ln in judged.values())
    rows: list[dict[str, Any]] = []
    detail: list[dict[str, Any]] = []
    both = agree = 0
    counts: Counter[str] = Counter()
    flags: Counter[tuple[str, str]] = Counter()
    lane_reads: Counter[str] = Counter()
    lane_flags: Counter[str] = Counter()
    qclass: Counter[str] = Counter()
    defect_sets: Counter[str] = Counter()
    for it in items:
        key = (it["qid"], it["pid"])
        r = {s: reads.get((*key, s)) for s in (1, 2, 3)}
        g = {s: (r[s]["grade"] if r[s] else None) for s in (1, 2, 3)}
        unverified = False
        for s in (1, 2, 3):
            if r[s] is None or g[s] is None:
                continue
            lane_reads[r[s]["lane"]] += 1
            if r[s]["record"].get("defect") is not None:
                counts["reads carrying a defect class (grade 0)"] += 1
                defect_sets.update(it["sets"])
            if g[s] >= 2:
                mode = quote.s1_quote_match(r[s]["record"].get("quote"), it["text"])
                qclass[mode or "refused"] += 1
                if mode is None:
                    unverified = True
                    lane_flags[r[s]["lane"]] += 1
                    flags[("language", str(it.get("chunk_language") or "?"))] += 1
                    flags[("grade", str(g[s]))] += 1
        if g[1] is None or g[2] is None:
            rel: bool | None = None
            counts["pairs settled without a grade"] += 1
        else:
            both += 1
            a, b = g[1] >= 2, g[2] >= 2
            if a == b:
                agree += 1
                rel = a
            elif g[3] is None:
                rel = None
                counts["pairs settled without a grade"] += 1
                counts["of them, split with no third grade"] += 1
            else:
                rel = g[3] >= 2
                counts["pairs settled by a third read"] += 1
        counts["pairs with a quote_unverified read"] += unverified
        rows.append(
            {
                "qid": it["qid"],
                "pid": it["pid"],
                "stratum": it["stratum"],
                "pclass": it["pclass"],
                "sets": list(it["sets"]),
                "relevant": rel,
            }
        )
        detail.append(
            {
                "qid": it["qid"],
                "pid": it["pid"],
                "grades": [g[1], g[2], g[3]],
                "relevant": rel,
                "quote_unverified": unverified,
                "chunk_language": it.get("chunk_language"),
                "pclass": it["pclass"],
            }
        )
    agreement = agree / both if both else 0.0
    hot = sorted(
        sid
        for sid, n in lane_reads.items()
        if n and lane_flags[sid] / n > QUOTE_AUDIT_SHARE and sid not in quote_audited
    )
    if hot:
        raise Refused(
            f"{len(hot)} lanes hold more than 1 quote-flagged read in 10 ({', '.join(hot)}): audit their transcripts "
            "(LANE.14), then name them as audited; a quote flag alone never changes a grade"
        )
    lines = [
        f"S1 FOLD pairs {len(rows)} | read twice with two grades {both} | reads 1 and 2 agree on {agree} | agreement "
        f"{agreement:.3f} | " + " | ".join(f"{k} {v}" for k, v in sorted(counts.items())),
        f"S1 FOLD planted passages: lanes counted {len(counted)} (superseded by a rescue {len(lanes) - len(counted)}) | "
        f"lanes judged ({labels.MIN_PLANTED} or more planted) {len(judged)} | under the floor {labels.PLANTED_FLOOR:.2f}: "
        f"{sum(1 for ln in judged.values() if ln['catch'] < labels.PLANTED_FLOOR)} | lowest catch "
        + (f"{min(ln['catch'] for ln in judged.values()):.2f}" if judged else "none")
        + f" | kit_ok {kit_ok}",
        "S1 FOLD quote check (s1_quote.py), reads graded 2 or 3: "
        + " ".join(f"{k} {v}" for k, v in sorted(qclass.items()))
        + " | quote_unverified by passage language: "
        + (
            " ".join(f"{k} {v}" for (kind, k), v in sorted(flags.items()) if kind == "language")
            or "none"
        )
        + " | by grade: "
        + (
            " ".join(f"{k} {v}" for (kind, k), v in sorted(flags.items()) if kind == "grade")
            or "none"
        )
        + " | by lane: "
        + (
            " ".join(f"{sid} {n}/{lane_reads[sid]}" for sid, n in sorted(lane_flags.items()))
            or "none"
        ),
        "S1 FOLD reader output faults, all lanes: "
        + (
            " | ".join(
                f"{k} {v}"
                for k, v in sorted(sum((ln["counts"] for ln in lanes.values()), Counter()).items())
                if k not in ("records wanted", "graded")
            )
            or "none"
        ),
    ]
    return {
        "rows": rows,
        "detail": detail,
        "agreement": agreement,
        "kit_ok": kit_ok,
        "counts": dict(counts),
        "lines": lines,
        # set marks: printed at a scoring only, never at the canary
        "set_lines": [
            "S1 FOLD reads carrying a defect class (grade 0), by set mark: "
            + (" ".join(f"{k} {v}" for k, v in sorted(defect_sets.items())) or "none")
        ],
    }


def canary_lines(items: Sequence[Mapping[str, Any]], folded: Mapping[str, Any]) -> list[str]:
    """The label canary's attribution lines (card stage 4), all sets pooled: no set mark is read here."""
    by = {(d["qid"], d["pid"]): d for d in folded["detail"]}
    split: Counter[int] = Counter()
    cell: dict[str, list[int]] = {}
    for it in items:
        d = by[(it["qid"], it["pid"])]
        g1, g2, _g3 = d["grades"]
        for g in (g1, g2):
            if g is not None and g < 2:
                split[g] += 1
        if g1 is not None and g2 is not None and it["pclass"] == "P1":
            c = cell.setdefault(f"en>{it.get('chunk_language') or '?'}", [0, 0])
            c[0] += 1
            c[1] += (g1 >= 2) == (g2 >= 2)
    grades: Counter[int] = Counter(g for d in by.values() for g in d["grades"][:2] if g is not None)
    return [
        f"S1 CANARY pairs {len(items)} | agreement {folded['agreement']:.3f} | kit_ok {folded['kit_ok']}",
        "S1 CANARY grades of reads 1 and 2, all sets pooled: "
        + " ".join(f"{g}: {grades[g]}" for g in (0, 1, 2, 3)),
        f"S1 CANARY not-relevant reads by grade, all sets pooled: 0: {split[0]} | 1: {split[1]}",
        "S1 CANARY agreement by P1 cell (pairs read twice): "
        + (" | ".join(f"{k} {v[1]} of {v[0]}" for k, v in sorted(cell.items())) or "none"),
        "S1 CANARY content check: "
        + (
            "STOP, every read holds one grade (a reader that does not read)"
            if len([g for g in grades if grades[g]]) <= 1
            else "the grades vary"
        ),
    ]


SCORINGS = ("first", "after-repair", "after-blocks")
KIT_GUARD = "the label kit's planted-passage floor was not met"  # s1_rule.py's own words for the kit_ok guard
BLOCK_STYLE = {"doc-block": "DOC", "subj-block": "SUBJ"}


def filler_flagged(run: Path) -> set[str]:
    """The question ids the pack manifests of this run root flag as template filler (D-1017; DOC only)."""
    out: set[str] = set()
    for p in sorted(run.resolve().glob("pack-manifest-*.json")):
        man = json.loads(p.read_text(encoding="utf-8"))
        out |= {str(q["qid"]) for q in man.get("questions", []) if q.get("filler_flag")}
    return out


def filler_lines(run: Path, folded: Mapping[str, Any], rule: Any) -> str:
    """REPORT-ONLY (D-1017, the EVAL.32 filler trigger): the same rule over the rows WITHOUT the filler-flagged
    questions, printed after the scoring; never in the ledger, never read by C0 or by any guard."""
    flagged = filler_flagged(run)
    if not flagged:
        return ""
    rows = [r for r in folded["rows"] if str(r["qid"]) not in flagged]
    n_q = len({str(r["qid"]) for r in folded["rows"] if str(r["qid"]) in flagged})
    head = (
        f"S1 REPORT-ONLY, never read by C0 (D-1017): the scoring WITHOUT the {n_q} filler-flagged questions "
        f"({len(folded['rows']) - len(rows)} pairs left out, {len(rows)} kept)"
    )
    if not rows:
        return head + ": no pair left\n"
    return head + "\n" + rule.render(rule.score(rows, folded["agreement"], folded["kit_ok"])) + "\n"


def score(
    run: Path,
    items: Sequence[Mapping[str, Any]],
    folded: Mapping[str, Any],
    manifests: Sequence[Mapping[str, Any]],
    *,
    mode: str,
) -> dict[str, Any]:
    """Score once through the pinned rule. The fold must cover every pair of the manifests. ``mode``:
    first         the planned read's scoring: the ledger is empty and every item is of the planned scope;
    after-repair  the last scoring read NO READING (instrument) with the planted-passage floor as its ONLY guard, a
                  rescue changed the fold, and no scoring after a repair is recorded yet: this one replaces it;
    after-blocks  the ONE re-scoring after the owner's answer on the blocks: it adds blocks, and only blocks the
                  standing scoring named."""
    rule = pins.rule()
    if mode not in SCORINGS:
        raise Refused(f"unknown scoring {mode!r}")
    want = {(p["qid"], p["pid"]) for m in manifests for p in m["pairs"]}
    got = {(r["qid"], r["pid"]) for r in folded["rows"]}
    if want != got or len(got) != len(folded["rows"]):
        raise Refused(
            "the fold does not cover exactly the pairs of the set manifests: no scoring on a part"
        )
    scopes = sorted({str(i["scope"]) for i in items})
    run = run.resolve()
    ledger_p = run / "scorings.json"
    ledger = json.loads(ledger_p.read_text(encoding="utf-8")) if ledger_p.is_file() else []
    last = ledger[-1] if ledger else None
    rows_text = pins.dump_jsonl(folded["rows"])
    rows_sha = pins.sha_bytes(rows_text.encode("utf-8"))
    if mode == "first":
        if ledger:
            raise Refused("a scoring is recorded: the first scoring is run once")
        if scopes != ["planned"]:
            raise Refused("the first scoring is the planned read's: it holds no block")
    elif mode == "after-repair":
        if last is None or last["verdict"] != "NO READING" or last["kind"] != "instrument":
            raise Refused(
                "a scoring after a repair follows a NO READING (instrument) scoring, and nothing else"
            )
        if any(e["mode"] == "after-repair" for e in ledger):
            raise Refused(
                "a scoring after a repair is recorded: a second NO READING of that kind ends S1 and goes to the "
                "owner as it stands (C0)"
            )
        if last["guards"] != [KIT_GUARD]:
            raise Refused(
                "the last scoring's guards are not the planted-passage floor alone: the rescue is the only repair "
                "this run root holds (an agreement repair is a new card revision, a new tag and a new run root)"
            )
        same = (last["rows_sha256"], last["agreement"], last["kit_ok"]) == (
            rows_sha,
            folded["agreement"],
            folded["kit_ok"],
        )
        if last["pairs"] != len(got) or last["scopes"] != scopes or same:
            raise Refused(
                "a repair re-reads the SAME pairs and must change the fold (its rows, its agreement or kit_ok): "
                "nothing was repaired"
            )
    else:
        if last is None:
            raise Refused(
                "the first scoring is the planned read's; the one re-scoring follows the owner's answer on the blocks"
            )
        if any(e["mode"] == "after-blocks" for e in ledger):
            raise Refused(
                "the re-scoring after the blocks is recorded: there is no third scoring (card stage 6)"
            )
        added = [sc for sc in scopes if sc not in last["scopes"]]
        if not added or last["pairs"] >= len(got):
            raise Refused(
                "the re-scoring reads no new pair: the first scoring stands (a declined block is not re-scored)"
            )
        unnamed = [sc for sc in added if BLOCK_STYLE.get(sc) not in last["blocks"]]
        if unnamed:
            raise Refused(
                f"the standing scoring did not name the block {', '.join(unnamed)}: only a named block is read "
                "(a guard names none: its repair comes first)"
            )
    n = len(ledger) + 1
    rows_p = pins.local_only(run / "local-only" / f"rows-scoring-{n}.jsonl")
    pins.excl_write(rows_p, rows_text)
    result = rule.score(folded["rows"], folded["agreement"], folded["kit_ok"])
    text = "\n".join([*folded["lines"], *folded.get("set_lines", []), rule.render(result)]) + "\n"
    text += filler_lines(run, folded, rule)
    out_p = run / f"scoring-{n}.txt"
    pins.excl_write(out_p, text)
    ledger.append(
        {
            "scoring": n,
            "mode": mode,
            "scopes": scopes,
            "pairs": len(got),
            "rows_sha256": rows_sha,
            "agreement": folded["agreement"],
            "kit_ok": folded["kit_ok"],
            "output_sha256": pins.sha_file(out_p),
            "rule_sha256": pins.PINS[f"{pins.CARD_REL}/s1_rule.py"],
            "verdict": result["verdict"],
            "kind": result["kind"],
            "guards": list(result["guards"]),
            "blocks": list(result["blocks"]),
        }
    )
    pins.write_json(ledger_p, ledger)
    return {"result": result, "text": text, "output": str(out_p)}
