"""M12 KIT G6, L3-C THE STOP POINT AT THE FIRST SHARD (B3; PREREG-xc2-r4 R7 (i) (b); card 4.2 row 30; CONTRACT-S3A
section 5 G6).

Card 4.2 row 30, verbatim: "When the M12 canary shards are consolidated, T_nn on them is printed per language before
any further M12 shard is dispatched. Under 0.10 in en or ru: ONE owner line (OQ-L3) with the canary's count, the cost
of the remaining shards, and two options: (1) finish M12 as planned; (2) stop: the naming half is recorded 'not read,
stopped by the owner at the canary on a T_nn of <count>', Leg S's labels are not bought, the card ends with S2's
reading, no PASS, and xp1 returns to the design seat with the headroom figure. The controller decides nothing here and
no reading switches anything (EVAL.10)."

  check         ``canary-check --run R``: the canary units (the chunks of the canary waves' manifests) rebuilt by the
                pinned ``m12.prefix`` + ``m12.pooled_units`` over the candidate prefix (OD-2), scored by the PINNED
                ``m12.score`` on the consolidated label file; T_nn printed per language; score/canary.json. Under the
                rules' L3 min_difference (0.10) in a language of ``languages.cells``: OQ-L3.txt (counts: the canary's
                T_nn count, the remaining shards' cost (``gates.remaining_cost``: B1's size rule on the canary's
                measured values less the billed so far), the two options) and the HOLD in state.json.
                A-5: the canary's known answers are read against the ROWS
                kit's own stop rule (B2's plants.check over the canary's fold); a miss beyond it is an EVAL.32 STOP
                (the KNOWN-ANSWERS hold: stage-main refuses until KNOWN-ANSWERS-ANSWER.txt names a D-row and
                "resume" or "stop", A-22). A canary T_nn with no resolved T1 entry in en or ru is a STOP (A-21).
  apply_answer  the hold read by stage-main: OQ-L3-ANSWER.txt (the controller's, naming the D-row) names option 1
                (the hold is released) or option 2 (state.stopped "stopped by the owner at the canary on a T_nn of
                <count>"; every later stage verb refuses; a STOP). Anything else: the hold stands (refused).
Counts and words only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import gates as G
from m12kit import state as ST

SCHEMA = "xp-m12kit-canary/1"
FILE = "canary.json"
OQ_FILE = "OQ-L3.txt"
ANSWER_FILE = "OQ-L3-ANSWER.txt"
OPTION = re.compile(r"\boption\s*\(?\s*([12])\s*\)?", re.IGNORECASE)
#: A-22: the controller's answer to the known-answer STOP at the canary (a D-row and "resume" or "stop")
KNOWN_ANSWER_FILE = "KNOWN-ANSWERS-ANSWER.txt"
RESUME_OR_STOP = re.compile(r"\b(resume|stop)\b", re.IGNORECASE)
#: F-M1 (e): the persistent marker an unreadable canary T_nn writes (A-21; counts only) and its controller answer (one
#: D-row releases it)
UNREADABLE_FILE = "CANARY-UNREADABLE.txt"
UNREADABLE_ANSWER_FILE = "CANARY-UNREADABLE-ANSWER.txt"


def candidate_n(rules: Mapping[str, Any], draw: Mapping[str, Any]) -> dict[str, int]:
    """OD-2: the candidate prefix, chunks_max_per_language or a language's order length if shorter."""
    from xprompt import margins as MG

    cap = int(MG.number(rules, "m12", "chunks_max_per_language"))
    return {
        lang: min(cap, len(b.get("order") or []))
        for lang, b in sorted((draw.get("by_language") or {}).items())
        if b.get("order")
    }


def canary_chunks(run_root: Path, st: Mapping[str, Any]) -> set[str]:
    """The chunk ids of the units the canary waves staged (manifests' uids through frozen/units.json)."""
    by_uid = {
        str(u["uid"]): str(u["chunk_id"])
        for us in G.units_doc(run_root)["by_language"].values()
        for u in us
    }
    out: set[str] = set()
    for m in G.manifests_of(run_root, st, "canary"):
        for uid in m.get("uids") or []:
            if str(uid) not in by_uid:
                raise K.Refused("G6 L3-C: a canary uid is in no frozen unit")
            out.add(by_uid[str(uid)])
    return out


def _count(tn: Mapping[str, Any]) -> str:
    return f"{int(tn.get('k') or 0)}/{int(tn.get('n') or 0)} ({tn.get('rate')})"


def check(run_root: Path, env: G.Env) -> tuple[dict[str, Any], list[str], bool]:
    """canary-check (on the real root after G1, F-m10). Writes score/canary.json (the T_nn per language, "under",
    "unreadable", the known-answer check) and, as the canary reads: OQ-L3.txt and its hold; the KNOWN-ANSWERS hold
    (A-5); CANARY-UNREADABLE.txt and its hold (A-21 / F-M1 (e)). Returns (canary.json, lines, held: exit 3). An xc3
    names round reads its known answers only (m12kit.xc3.canary_check; DESIGN-XC3 2.4: G6 off)."""
    from xprompt import m12
    from xprompt import margins as MG

    from m12kit import xc3

    run_root = Path(run_root)
    if xc3.is_xc3(run_root):
        return xc3.canary_check(run_root, env)
    st = ST.load(run_root)
    ST.refuse_if_stopped(st)
    if not K.is_rehearsal(run_root):
        G.g1_pins(env.git, env.pins_check)
    if not ST.waves(st, "canary"):
        raise K.Refused("G6 L3-C: no canary staged")
    lp = Path(run_root) / "local-only" / "labels" / "labels.json"
    if not lp.is_file():
        raise K.Refused("G6 L3-C: the canary is not consolidated (labels/labels.json absent)")
    labels = K.read_json(lp)
    rules = MG.load_rules(K.RULES)
    mat = G.material(run_root)
    draw = K.read_json(mat.draw)
    t1, x = m12.side_entities(mat.t1, "T1"), m12.side_entities(mat.x, "X")
    pooled = m12.pooled_units(m12.prefix(draw, candidate_n(rules, draw)), t1, x)
    chunks = canary_chunks(run_root, st)
    units = {
        lang: [u for u in us if u["chunk_id"] in chunks] for lang, us in sorted(pooled.items())
    }
    units = {lang: us for lang, us in units.items() if us}
    if sum(len(us) for us in units.values()) != len(chunks):
        raise K.Refused("G6 L3-C: a canary chunk is outside the candidate prefix (OD-2)")
    try:
        sc = m12.score(rules, units, t1, x, labels)
    except MG.Refused as exc:
        raise K.Refused(f"G6 L3-C: the pinned m12 score refused on the canary: {exc}") from exc
    bar = MG.number(rules, "rules", "L3", "min_difference")
    cells = MG.languages(rules, "cells")
    per = {
        lang: {
            "T_nn": b["T_nn"],
            "chunks": int((b.get("counts") or {}).get("chunks", 0)),
            "surfaces": int((b.get("counts") or {}).get("surfaces", 0)),
        }
        for lang, b in sorted((sc.get("by_language") or {}).items())
    }
    unread = [
        lang for lang in cells if lang not in per or (per[lang]["T_nn"] or {}).get("rate") is None
    ]
    under = [
        lang for lang in cells if lang not in unread and float(per[lang]["T_nn"]["rate"]) < bar
    ]
    # A-5: the canary's known answers against the ROWS kit's own stop rule (B2's plants.check, the sealed rows_rule G2)
    pres = env.kit.plants.check(G.plants_doc(run_root), G.fold(run_root, env, st))
    doc = {
        "schema": SCHEMA,
        "bar": bar,
        "by_language": per,
        "under": under,
        "unreadable": unread,
        "hold": bool(under or unread or pres.get("stop")),
        "labels_sha256": K.sha_file(lp),
        "known_answer": sc.get("known_answer"),
        "known_answer_check": {k: pres.get(k) for k in ("planted", "missed", "stop")},
        "rules_sha256": MG.rules_sha256(K.RULES),
        "of_record": mat.of_record,
        "note": "a handful of chunks carries no verdict: the canary only triggers the question (card 4.2 row 30)",
    }
    lines = [
        f"M12KIT CANARY {lang}: T_nn {_count(p['T_nn'])} on {p['chunks']} chunk(s), {p['surfaces']} surface(s)"
        for lang, p in per.items()
    ]
    lines += [str(x) for x in env.kit.plants.summary_lines(pres)]
    K.write_json(K.local_only(run_root) / "score" / FILE, doc)
    if pres.get("stop"):
        st = ST.with_hold(st, ST.HOLD_KNOWN_ANSWERS)
        lines.append(
            "M12KIT CANARY: STOP (EVAL.32): the canary's known answers miss beyond the ROWS kit's stop rule (A-5); no "
            f"main wave is staged on a broken instrument until {KNOWN_ANSWER_FILE} names a D-row and resume or stop"
        )
    if unread:
        line = (
            f"CANARY-UNREADABLE: the M12 canary's T_nn is unreadable in {' and '.join(unread)} (no resolved T1 entry; "
            + "; ".join(
                f"{lang} {_count(per[lang]['T_nn']) if lang in per else '0/0 (None)'}"
                for lang in unread
            )
            + "): a STOP to the controller, never read as under or over 0.10 (A-21; EVAL.33); size and stage-main "
            f"refuse until {UNREADABLE_ANSWER_FILE} names one D-row"
        )
        K.write_text(Path(run_root) / UNREADABLE_FILE, line + "\n")
        st = ST.with_hold(st, ST.HOLD_UNREADABLE)
        lines.append(f"M12KIT CANARY: STOP: {line}")
    if not under:
        ST.save(run_root, st)
        if not unread:
            lines.append(
                f"M12KIT CANARY: T_nn at or over {bar} in {' and '.join(cells)}: no owner question"
            )
        return doc, lines, bool(doc["hold"])
    count = "; ".join(f"{lang} {_count(per[lang]['T_nn'])}" for lang in under)
    cost = G.remaining_cost(run_root, env, st)
    oq = (
        f"OQ-L3: the M12 canary's T_nn is under {bar} in {' and '.join(under)} ({count}); the remaining M12 shards "
        f"cost {cost}. Options: (1) finish M12 as planned; (2) "
        f"stop: the naming half is recorded 'not read, stopped by the owner at the canary on a T_nn of {count}', "
        "Leg S's labels are not bought, the card ends with S2's reading, no PASS, and xp1 returns to the design seat "
        "with the headroom figure. The controller decides nothing here (EVAL.10)."
    )
    K.write_text(Path(run_root) / OQ_FILE, oq + "\n")
    ST.save(run_root, ST.with_hold(st, ST.HOLD_OQ_L3))
    lines += [
        oq,
        f"M12KIT CANARY: HOLD (size and stage-main refuse until {ANSWER_FILE} names option 1, or option 2 stops the "
        "round, with a D-row)",
    ]
    return doc, lines, True


def stop_count(run_root: Path) -> str:
    cp = Path(run_root) / "local-only" / "score" / FILE
    if not cp.is_file():
        raise K.Refused("G6 L3-C: score/canary.json is absent (canary-check first)")
    c = K.read_json(cp)
    return "; ".join(f"{lang} {_count(c['by_language'][lang]['T_nn'])}" for lang in c["under"])


# ================================================================================================== the answers
def oq_l3_option(run_root: Path) -> str | None:
    """OQ-L3-ANSWER.txt's option ("1" or "2"), None when absent; a file naming no D-row or not exactly one option
    refuses."""
    ap = Path(run_root) / ANSWER_FILE
    if not ap.is_file():
        return None
    text = ap.read_text(encoding="utf-8")
    options = sorted(set(OPTION.findall(text)))
    if not G.D_ROW.search(text) or len(options) != 1:
        raise K.Refused(
            f"G6 L3-C: HOLD: {ANSWER_FILE} must name exactly one of option 1 / option 2 and a D-row"
        )
    return options[0]


def known_answer_word(run_root: Path) -> str | None:
    """KNOWN-ANSWERS-ANSWER.txt's word ("resume" or "stop"), None when absent; no D-row or not exactly one word
    refuses."""
    ap = Path(run_root) / KNOWN_ANSWER_FILE
    if not ap.is_file():
        return None
    text = ap.read_text(encoding="utf-8")
    words = sorted({w.lower() for w in RESUME_OR_STOP.findall(text)})
    if not G.D_ROW.search(text) or len(words) != 1:
        raise K.Refused(
            f"G6 known answers: {KNOWN_ANSWER_FILE} must name a D-row and exactly one of resume / stop"
        )
    return words[0]


def unreadable_released(run_root: Path) -> bool:
    """CANARY-UNREADABLE-ANSWER.txt names exactly one D-row (F-M1 (e)); absent: False; any other count refuses."""
    ap = Path(run_root) / UNREADABLE_ANSWER_FILE
    if not ap.is_file():
        return False
    if len(set(G.D_ROW.findall(ap.read_text(encoding="utf-8")))) != 1:
        raise K.Refused(f"F-M1 (e): {UNREADABLE_ANSWER_FILE} must name exactly one D-row")
    return True


def apply_answer(run_root: Path, st: Mapping[str, Any]) -> dict[str, Any]:
    """OQ-L3's answer: option 1 releases the hold (saved); option 2 stops the round (saved, then Stop); absent or
    malformed: refused."""
    opt = oq_l3_option(run_root)
    if opt is None:
        raise K.Refused(
            f"G6 L3-C: HOLD (OQ-L3 stands): {ANSWER_FILE} does not name option 1 or 2 with a D-row"
        )
    if opt == "1":
        new = ST.without_hold(st, ST.HOLD_OQ_L3)
        ST.save(run_root, new)
        return new
    why = f"stopped by the owner at the canary on a T_nn of {stop_count(run_root)}"
    ST.save(run_root, ST.with_stop(st, why))
    raise G.Stop(f"G6 L3-C: option 2: {why}; every later stage verb refuses")


def apply_known_answers(run_root: Path, st: Mapping[str, Any]) -> dict[str, Any]:
    """A-22: the KNOWN-ANSWERS answer: "resume" releases the hold (saved); "stop" sets state.stopped (saved, then
    Stop); absent or malformed: refused. No reading releases it."""
    word = known_answer_word(run_root)
    if word is None:
        raise K.Refused(
            "G6 known answers: the canary's known answers missed beyond the ROWS kit's stop rule (A-5, an EVAL.32 "
            f"STOP): {KNOWN_ANSWER_FILE} does not name a D-row and resume or stop"
        )
    if word == "resume":
        new = ST.without_hold(st, ST.HOLD_KNOWN_ANSWERS)
        ST.save(run_root, new)
        return new
    why = "stopped by the controller at the canary: the known answers missed beyond the ROWS kit's stop rule (A-22)"
    ST.save(run_root, ST.with_stop(st, why))
    raise G.Stop(f"G6 known answers: stop: {why}; every later stage verb refuses")


# ================================================================================================== F-M1
def canary_phase(run_root: Path, st: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The manifests of the canary waves and their third / re-issue waves: every wave staged before the first main
    wave."""
    first_main = min((int(w["wave"]) for w in ST.waves(st, "main")), default=None)
    ids = [
        s
        for w in st.get("waves") or []
        if first_main is None or int(w["wave"]) < first_main
        for s in w["shards"]
    ]
    return [G.manifest(run_root, s) for s in ids]


def verify(run_root: Path, env: G.Env, st: Mapping[str, Any], verb: str) -> dict[str, Any]:
    """F-M1: size and stage-main re-derive the canary's state from its FILES (never from state.holds alone) and
    refuse, naming the clause, unless ALL hold:
      (a) labels/labels.json is the consolidation of a COMPLETE canary fold (B2's collect.complete empty over the
          canary waves and their third / re-issue waves; B2's label file over that fold, byte for byte);
      (b) score/canary.json exists, bound to that labels.json and to the current rules, with the known-answer check
          recorded;
      (e) canary.json reads no unreadable T_nn and no CANARY-UNREADABLE.txt stands, or CANARY-UNREADABLE-ANSWER.txt
          names one D-row;
      (d) canary.json's known-answer check did not stop, or KNOWN-ANSWERS-ANSWER.txt names resume (stop: the round
          stops);
      (c) canary.json's "under" is empty, or OQ-L3-ANSWER.txt names option 1 (option 2: the round stops).
    Every check reads first; only an answer's own effect writes (a released hold, or state.stopped and a Stop).
    Returns the state after the answers."""
    from xprompt import margins as MG

    if not ST.waves(st, "canary"):
        raise K.Refused(f"{verb}: no canary wave is staged")
    lo = Path(run_root) / "local-only"
    lp = lo / "labels" / "labels.json"
    pre = f"{verb}: the canary's state (re-read from its files)"
    if not lp.is_file():
        raise K.Refused(f"{pre}: (a) labels/labels.json is absent (consolidate the canary)")
    rules = MG.load_rules(K.RULES)
    udoc, pdoc = G.units_doc(run_root), G.plants_doc(run_root)
    f = env.kit.collect.fold(G.lo_of(run_root), udoc, pdoc, canary_phase(run_root, st), rules=rules)
    why = list(env.kit.collect.complete(f))
    if why:
        raise K.Refused(f"{pre}: (a) the canary fold is not complete ({'; '.join(why)})")
    doc = env.kit.consolidate.label_file(rules, udoc, f, env.kit.plants.check(pdoc, f))
    if K.sha_text(K.dumps(doc)) != K.sha_file(lp):
        raise K.Refused(
            f"{pre}: (a) labels/labels.json is not the consolidation of the complete canary fold (consolidate again)"
        )
    cp = lo / "score" / FILE
    if not cp.is_file():
        raise K.Refused(f"{pre}: (b) score/canary.json is absent (canary-check first)")
    c = K.read_json(cp)
    if c.get("labels_sha256") != K.sha_file(lp):
        raise K.Refused(
            f"{pre}: (b) score/canary.json is not of this labels.json (canary-check again)"
        )
    if c.get("rules_sha256") != MG.rules_sha256(K.RULES):
        raise K.Refused(
            f"{pre}: (b) score/canary.json is not of the current rules (canary-check again)"
        )
    kac = c.get("known_answer_check")
    if not isinstance(kac, Mapping) or not {"planted", "missed", "stop"} <= set(kac):
        raise K.Refused(
            f"{pre}: (b) score/canary.json records no known-answer check (canary-check again)"
        )
    if (
        c.get("unreadable") or (Path(run_root) / UNREADABLE_FILE).is_file()
    ) and not unreadable_released(run_root):
        raise K.Refused(
            f"{pre}: (e) the canary's T_nn is unreadable ({UNREADABLE_FILE}): {UNREADABLE_ANSWER_FILE} does not "
            "name one D-row"
        )
    word = known_answer_word(run_root) if kac.get("stop") else None
    if kac.get("stop") and word is None:
        raise K.Refused(
            f"{pre}: (d) the canary's known answers missed beyond the ROWS kit's stop rule: {KNOWN_ANSWER_FILE} "
            "does not name resume with a D-row"
        )
    opt = oq_l3_option(run_root) if c.get("under") else None
    if c.get("under") and opt is None:
        raise K.Refused(
            f"{pre}: (c) canary.json reads T_nn under {c.get('bar')} in {' and '.join(c['under'])}: {ANSWER_FILE} "
            "does not name option 1 with a D-row"
        )
    out = dict(st)
    if word is not None:
        out = apply_known_answers(
            run_root, out
        )  # resume: the hold released; stop: the round stops (Stop)
    if opt is not None:
        out = apply_answer(
            run_root, out
        )  # option 1: the hold released; option 2: the round stops (Stop)
    if ST.HOLD_UNREADABLE in (out.get("holds") or []):
        out = ST.without_hold(out, ST.HOLD_UNREADABLE)
        ST.save(run_root, out)
    return out
