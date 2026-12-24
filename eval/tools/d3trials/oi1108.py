"""OI-1108: d3 at the citation-support site (cite_precheck), the ZERO-MODEL-CALL pieces of stage 0 and of the rule.

Plan: eval/reports/session-144/lanes/s144-oi1108/PLAN-OI1108.txt (r3); PREREG: PREREG-OI1108-DRAFT.txt (same folder).
Rule key T1-SITE = d3card's T1 fit, gates, bars and required classes (eval/reports/session-142/lanes/d3-cards/
instrument/d3card.py, loaded pinned by d3trials.score.load_rule) with the plan's deviations:
  (i)   the question is the site's yes/no (km.decide.sites.question_for("cite_precheck"));
  (ii)  the unit is a SENTENCE; its p is the MAX of P(yes) over every chunk passage it cites (one state each);
  (iii) a state whose answer fails label_mass >= 0.99 or argmax_is_label scores NOT CLEARED (p 0.0) and is counted;
  (iv)  no passage-order variant slice (a max over separate per-passage calls cannot depend on passage order);
  (v)   the CLUSTER GUARD: every gate is also read on an answer-cluster bootstrap; a gate whose Wilson and bootstrap
        readings disagree is OPEN.

    python eval/tools/d3trials/oi1108.py stage0 --r7-run-root R7 --out RUN [--path-from A --path-to B]
    python eval/tools/d3trials/oi1108.py fit    --run RUN --results RUN/stage0-d3/local-only/results.jsonl --out FIT
    python eval/tools/d3trials/oi1108.py c3     --deviations P --deviations-sha256 H --out OUT [--reps 200]

``stage0`` (no model, no DB, no network) turns rater round 7's DEV double-read units (CITE-CAL-v1; lane s143-r7) into
the site's states: both_S -> supported, both_N -> natural_unsupported, and the stage-A pack's clause_fused /
number_swap / cite_swap items, each sentence as one state per CHUNK passage it cites
("SENTENCE: <sentence>\\nSOURCE: <passage[:4000]>", km.decide.state's cite_precheck template). It writes
RUN/local-only/stage0/units.jsonl (supportq's recorded-mode contract: unit, lang, doc, state, state_sha256) and
RUN/local-only/stage0/map.jsonl (unit -> sentence, class, gold, cluster), and the counts-only RUN/counts/stage0.json
with both files' sha256. Its label read is checked against round 7's assemble.json (equal or REFUSED).
``fit`` scores supportq's results.jsonl on the map (no call) and writes the T1-SITE fit (canonical bytes + sha256).
``c3`` is the zero-cost C3 / C4 evidence on SYNTHESIZED d3 outputs (R-139-13): a known-good and a known-worse arm at
the planned sizes, P(same verdict) over seeded replicates, the cluster guard included.
Text is written only under RUN/local-only/ (LANE.09); every printed line is a count, an id, a path or a sha256.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from d3trials import driver, score  # noqa: E402
from km.common.config import decide_same_model  # noqa: E402
from km.common.jsonl import jsonl_lines  # noqa: E402
from km.decide import sites as S  # noqa: E402
from km.decide.state import PASSAGE_CHARS  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
R7_DIR = REPO / "scripts" / "d3"
SITE = "cite_precheck"
RULE_KEY = "T1-SITE"
SEED = "oi1108-v1"
CONSTRUCTED = ("clause_fused", "number_swap", "cite_swap")
#: the DEV size each swap class is topped up to by round 7's own construction rules (no read)
SWAP_DEV = 64
#: the stage-0 repeat slice (C4 RERUN): this share of sentences (0.20: a 10 % slice of half 1 must be >= 10 % of its rows), every state of each, sent a second time
REPEAT_SHARE = 0.20
CLASS_OF_OUTCOME = {"both_S": "supported", "both_N": "natural_unsupported"}
MIN_LABEL_MASS = 0.99
BOOT_REPS = 2000
EXIT_OK, EXIT_PROBLEM, EXIT_REFUSED = 0, 3, 4


class Refused(ValueError):
    """A precondition failed: nothing is written."""


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(Path(p).read_bytes())


def site_state(sentence: str, passage: str) -> str:
    """The text the drainer sends for a cite_precheck row (km.decide.state.build, site cite_precheck)."""
    return f"SENTENCE: {sentence.strip()}\nSOURCE: {passage[:PASSAGE_CHARS]}"


def text_key(text: str) -> str:
    return sha256_bytes((text or "").encode("utf-8"))


def opaque(*parts: str) -> str:
    return "s0" + sha256_bytes("\x1f".join((SEED, *parts)).encode("utf-8"))[:20]


# ------------------------------------------------------------------------------------------------ stage 0 (build)


def _r7() -> tuple[Any, Any]:
    if str(R7_DIR) not in sys.path:
        sys.path.insert(0, str(R7_DIR))
    import r7_kit as kit  # type: ignore[import-not-found]
    import r7_lib as lib  # type: ignore[import-not-found]

    return kit, lib


def r7_outcomes(r7_root: Path, path_from: str | None, path_to: str | None) -> tuple[dict, dict]:
    """(candidate key -> consolidated outcome, the kit's units) from round 7's shard outputs. The kit's audit guard
    is not called (its audits name the shards' paths at audit time); the read is accepted only when its totals equal
    the round's own assemble.json."""
    kit, lib = _r7()
    st = kit.load_state(r7_root)
    if st is None:
        raise Refused(f"round-7 run root {r7_root} has no kit MANIFEST")
    man, units = st
    groups, probs = kit.select_groups(man, r7_root / "local-only", None)
    if probs:
        raise Refused(f"round-7 groups: {len(probs)} problem(s)")
    gids = {g["group"] for g in groups}
    labels: dict[str, dict[str, str]] = {r: {} for r in lib.READS}
    for sh in man["shards"]:
        if sh["group"] not in gids:
            continue
        if path_from and path_to:
            for f in ("output", "prompt", "render"):
                sh[f] = sh[f].replace(path_from, path_to)
        got, pr = kit.read_shard(sh)
        if pr:
            raise Refused(f"round-7 shard {sh['sid']}: {len(pr)} problem(s)")
        labels[sh["read"]].update(got)
    out = lib.score(labels, units)["outcome"]
    mine = Counter(out[k] for k in out if units[k].get("kind") == "candidate")
    want = json.loads((r7_root / "counts" / "assemble.json").read_text(encoding="utf-8"))
    if dict(mine) != want["score"]["candidate_outcomes"]:
        raise Refused(
            "the round-7 label read does not reproduce assemble.json's candidate outcomes"
        )
    return out, units


def _capture_kinds(
    r7_root: Path,
) -> tuple[dict[tuple[str, int], str], dict[str, set[str]], list[dict[str, Any]]]:
    """(answer, cite id) -> block kind; text hash -> the kinds seen for it (the stage-A pack carries neither); the
    capture's ok rows (the cite-swap supply, r7_lib.other_blocks)."""
    by_cite: dict[tuple[str, int], str] = {}
    by_text: dict[str, set[str]] = defaultdict(set)
    rows: list[dict[str, Any]] = []
    for p in sorted(glob.glob(str(r7_root / "local-only" / "capture" / "*.ask-rows.jsonl"))):
        for line in jsonl_lines(Path(p).read_text(encoding="utf-8")):
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("outcome") != "ok":
                continue
            rows.append(r)
            for b in r.get("citations") or []:
                kind = b.get("kind") or "chunk"
                by_cite[(r["answer_id"], int(b["cite_id"]))] = kind
                by_text[text_key(b.get("text") or "")].add(kind)
    return by_cite, by_text, rows


def _kind(
    by_cite: Mapping[tuple[str, int], str], answer: str, cite_id: Any, c: Counter[str]
) -> str:
    """A passage's block kind from the capture; an unknown one fails CLOSED (not a chunk) and is counted."""
    k = by_cite.get((answer, int(cite_id)))
    if k is None:
        c["passage_kind_unknown"] += 1
        return "unknown"
    return k


def build_stage0(
    r7_root: Path, path_from: str | None = None, path_to: str | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """(units, map rows, counts). Pure over round 7's local-only files."""
    out, units = r7_outcomes(r7_root, path_from, path_to)
    by_cite, by_text, cap_rows = _capture_kinds(r7_root)
    c: Counter[str] = Counter()
    sentences: list[
        tuple[str, str, str, int, str, list[str]]
    ] = []  # sid, cls, cluster, gold, sentence, passages
    for key in sorted(out):
        u = units[key]
        if u.get("kind") != "candidate" or u.get("split", "dev") != "dev":
            continue
        cls = CLASS_OF_OUTCOME.get(out[key])
        if cls is None:
            c[f"dropped:{out[key]}"] += 1
            continue
        chunks = [
            p["text"] for p in u["passages"] if _kind(by_cite, u["answer"], p["id"], c) == "chunk"
        ]
        if not chunks:
            c[f"no_chunk_passage:{cls}"] += 1
            continue
        sentences.append(
            (opaque("cand", key), cls, u["cluster"], int(cls == "supported"), u["sentence"], chunks)
        )
    items_path = r7_root / "local-only" / "pack" / "items.jsonl"
    for line in jsonl_lines(items_path.read_text(encoding="utf-8")):
        if not line.strip():
            continue
        it = json.loads(line)
        if it["cls"] not in CONSTRUCTED:
            continue
        chunks, unresolved = [], 0
        for p in it["cited_passages"]:
            kinds = by_text.get(text_key(p["text"]), set())
            if not kinds:
                unresolved += 1
            if kinds == {"chunk"}:
                chunks.append(p["text"])
        c["pack_passage_unresolved"] += unresolved
        if not chunks:
            c[f"no_chunk_passage:{it['cls']}"] += 1
            continue
        sentences.append(
            (opaque("item", it["id"]), it["cls"], it["cluster"], 0, it["answer_sentence"], chunks)
        )
    # DEV swap top-up (PREREG C4 finding: 26 / 29 units cannot be bounded once one is cleared): number_swap and
    # cite_swap built by round 7's OWN deterministic rules (r7_lib.number_swap / cite_swap, construction truth, no
    # read) from DEV sentences BOTH readers read S, in a seeded order, up to SWAP_DEV units per class; a cite-swap
    # target must be a CHUNK block; a built sentence already in the class is skipped.
    _kit, lib = _r7()
    blocks = lib.other_blocks(cap_rows)
    have = {
        cls: {sen for _s, k, _c, _g, sen, _p in sentences if k == cls}
        for cls in ("number_swap", "cite_swap")
    }
    srcs = sorted(
        (
            k
            for k in out
            if out[k] == "both_S"
            and units[k].get("kind") == "candidate"
            and units[k].get("split", "dev") == "dev"
        ),
        key=lambda k: opaque("swap-order", k),
    )
    for cls in ("number_swap", "cite_swap"):
        for key in srcs:
            if len(have[cls]) >= SWAP_DEV:
                break
            u = units[key]
            if cls == "number_swap":
                got = lib.number_swap(u)
            else:
                chunk_blocks = [
                    b
                    for b in blocks.get(str(u["answer"]), [])
                    if _kind(by_cite, u["answer"], b["id"], c) == "chunk"
                ]
                got = lib.cite_swap(u, chunk_blocks)
            if got is None or got["sentence"] in have[cls]:
                continue
            chunks = [
                p["text"]
                for p in got["passages"]
                if _kind(by_cite, u["answer"], p["id"], c) == "chunk"
            ]
            if not chunks:
                continue
            have[cls].add(got["sentence"])
            c[f"topup:{cls}"] += 1
            sentences.append(
                (opaque("topup", cls, key), cls, u["cluster"], 0, got["sentence"], chunks)
            )
    unit_rows: list[dict[str, Any]] = []
    map_rows: list[dict[str, Any]] = []
    for sid, cls, cluster, gold, sentence, chunks in sentences:
        c[f"sentences:{cls}"] += 1
        for i, passage in enumerate(chunks):
            state = site_state(sentence, passage)
            uid = f"{sid}.{i}"
            unit_rows.append(
                {
                    "unit": uid,
                    "lang": "en",
                    "doc": cluster,
                    "state": state,
                    "state_sha256": S.sha256_hex(state),
                }
            )
            map_rows.append(
                {"unit": uid, "sentence": sid, "cls": cls, "gold": gold, "cluster": cluster}
            )
            c[f"states:{cls}"] += 1
            c["states_truncated"] += len(passage) > PASSAGE_CHARS
    return unit_rows, map_rows, dict(sorted(c.items()))


def _jsonl_bytes(rows: Sequence[Mapping[str, Any]]) -> bytes:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows).encode(
        "utf-8"
    )


def cmd_stage0(a: argparse.Namespace) -> int:
    run = Path(a.out).resolve()
    lo = run / "local-only"
    if not driver_ignored(lo):
        raise Refused(f"{lo} is not git-ignored: no corpus text is written")
    units, mrows, counts = build_stage0(Path(a.r7_run_root).resolve(), a.path_from, a.path_to)
    (lo / "stage0").mkdir(parents=True, exist_ok=True)
    ub, mb = _jsonl_bytes(units), _jsonl_bytes(mrows)
    (lo / "stage0" / "units.jsonl").write_bytes(ub)
    (lo / "stage0" / "map.jsonl").write_bytes(mb)
    doc = {
        "counts": counts,
        "units_sha256": sha256_bytes(ub),
        "map_sha256": sha256_bytes(mb),
        "units": len(units),
        "question_stamp": list(S.question_stamp(SITE)),
        "passage_chars": PASSAGE_CHARS,
    }
    (run / "counts").mkdir(parents=True, exist_ok=True)
    (run / "counts" / "stage0.json").write_text(
        json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(doc, sort_keys=True))
    return EXIT_OK


def driver_ignored(lo: Path) -> bool:
    """True when git reports ``<lo>/probe.jsonl`` ignored (the r7 kit's guard, reused); only THEN is it created."""
    import subprocess

    probe = lo / "probe.jsonl"
    anchor = next((p for p in (lo, *lo.parents) if p.is_dir()), Path("/"))
    rc = subprocess.run(
        ["git", "check-ignore", "-q", str(probe)], cwd=str(anchor), check=False, capture_output=True
    ).returncode
    if rc == 0:
        lo.mkdir(parents=True, exist_ok=True)
    return rc == 0


# ------------------------------------------------------------------------------------------------ the rule


def site_questions() -> dict[str, Any]:
    qid, _sha = S.question_stamp(SITE)
    return {qid: {"type": "noul", "instructions": S.question_for(SITE).instructions}}


def trial(rule: Any) -> Any:
    fit, counts = rule._t1(rule.T1_REQUIRED)
    return rule.Trial(
        RULE_KEY,
        "src/km/decide/state.py (site cite_precheck) + src/km/decide/retrieval.py:answer_rows",
        site_questions(),
        fit,
        counts,
        required=rule.T1_REQUIRED,
        variant_slice=None,
    )


def sentence_rows(
    map_rows: Sequence[Mapping[str, Any]], answers: Mapping[str, Mapping[str, Any] | None]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Sentence rows of the rule from per-state answers (deviation (ii) and (iii)). ``answers`` maps a unit to its
    first answer's fields (p_yes, label_mass, argmax_is_label) or None (no answer: a request error left)."""
    by_s: dict[str, dict[str, Any]] = {}
    c: Counter[str] = Counter()
    for m in map_rows:
        r = by_s.setdefault(
            m["sentence"],
            {
                "id": m["sentence"],
                "cls": m["cls"],
                "gold": m["gold"],
                "cluster": m["cluster"],
                "p": 0.0,
                "label_mass": 1.0,
                "argmax_is_label": True,
            },
        )
        a = answers.get(m["unit"])
        c["states"] += 1
        if a is None:
            c["request_errors"] += 1
            continue
        lm, am, p = a.get("label_mass"), a.get("argmax_is_label"), a.get("p_yes")
        if p is None or lm is None or am is not True or float(lm) < MIN_LABEL_MASS:
            c["diag_fail_not_cleared"] += 1
            continue
        r["p"] = max(r["p"], float(p))
    rows = sorted(by_s.values(), key=lambda r: r["id"])
    c["sentences"] = len(rows)
    return rows, dict(c)


def _share_bound(
    rows: Sequence[Mapping[str, Any]], hit: Callable[[Mapping[str, Any]], bool]
) -> float:
    n = len(rows)
    return sum(hit(r) for r in rows) / n if n else float("nan")


def cluster_guard(
    rule: Any, rows: Sequence[Mapping[str, Any]], t: float, *, reps: int = BOOT_REPS, seed: int = 0
) -> list[tuple[str, str, str]]:
    """Deviation (v): per gate, (gate id, Wilson state, bootstrap state). The bootstrap resamples answer CLUSTERS with
    replacement; its one-sided 95 % bound is the 95th (upper gate) or 5th (lower gate) percentile of the share."""
    tr = trial(rule)
    gates = tr.counts(rows, {"t_clear": t})
    by_c: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        by_c[str(r["cluster"])].append(r)
    keys = sorted(by_c)
    rng = random.Random(seed)
    draws: list[list[Mapping[str, Any]]] = []
    for _ in range(reps):
        pick: list[Mapping[str, Any]] = []
        for k in (rng.choice(keys) for _ in keys):
            pick.extend(by_c[k])
        draws.append(pick)
    out = []
    for g in gates:
        wil = rule.gate_state(g.kind, g.bar, g.k, g.n)
        cls = g.gid.split(".", 1)[1]

        def members(rs: Sequence[Mapping[str, Any]], cls: str = cls) -> list[Mapping[str, Any]]:
            return (
                [r for r in rs if r["gold"] == 1]
                if cls == "supported_cleared"
                else [r for r in rs if r["cls"] == cls]
            )

        shares = sorted(
            s for s in (_share_bound(members(d), lambda r: r["p"] >= t) for d in draws) if s == s
        )
        if not shares:
            boot = "OPEN"
        else:
            lo_b, hi_b = (
                shares[int(0.05 * (len(shares) - 1))],
                shares[int(0.95 * (len(shares) - 1))],
            )
            if g.kind == "upper":
                boot = "MET" if hi_b <= g.bar else ("MISSED" if lo_b > g.bar else "OPEN")
            else:
                boot = "MET" if lo_b >= g.bar else ("MISSED" if hi_b < g.bar else "OPEN")
        out.append((g.gid, wil, boot))
    return out


def reading(
    rule: Any,
    rows: Sequence[Mapping[str, Any]],
    fit: Any,
    deviations: Sequence[float],
    *,
    context: Mapping[str, Any] | None,
    strict: bool = True,
    reps: int = 200,
    boot_reps: int = BOOT_REPS,
) -> dict[str, Any]:
    """The WHOLE T1-SITE rule on held-out sentence rows: d3card.read_stable plus the cluster guard."""
    tr = trial(rule)
    res = rule.read_stable(
        tr, list(rows), fit, deviations, context=dict(context or {}), strict=strict, reps=reps
    )
    f = rule.as_fit(fit)
    if f.futile:
        return {
            "verdict": res.verdict,
            "futility": f.futile,
            "gates": [],
            "guards": list(res.guards),
        }
    cg = cluster_guard(rule, rows, f.thr["t_clear"], reps=boot_reps)
    states = [w if w == b else "OPEN" for _g, w, b in cg]
    guards_ok = all(ok for _n, ok in res.guards)
    v = rule.verdict(states, guards_ok=guards_ok)
    return {
        "verdict": v,
        "t_clear": f.thr["t_clear"],
        "gates": [
            {
                "gid": g.gid,
                "k": g.k,
                "n": g.n,
                "lo": round(g.lo, 4),
                "hi": round(g.hi, 4),
                "wilson": w,
                "bootstrap": b,
            }
            for g, (_gid, w, b) in zip(res.gates, cg, strict=True)
        ],
        "guards": [[n, ok] for n, ok in res.guards],
    }


def fit_doc(rule: Any, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    f = trial(rule).fit(list(rows))
    return {
        "rule": RULE_KEY,
        "rule_sha256": score.RULE_SHA256,
        "question_stamp": list(S.question_stamp(SITE)),
        "t_clear": f.thr["t_clear"],
        "off_grid": list(f.off_grid),
        "band": [[k, list(v)] for k, v in f.band],
        "futile": f.futile,
        "by_class": dict(sorted(Counter(r["cls"] for r in rows).items())),
    }


def read_answers(results: Path, sending: int = 1) -> dict[str, dict[str, Any] | None]:
    """supportq results.jsonl -> unit -> that sending's V0 answer (None: only errors). Sending 1 is every unit's
    "main" call; sending 2 is the seeded repeat slice (kind "repeat")."""
    out: dict[str, dict[str, Any] | None] = {}
    want = "main" if sending == 1 else "repeat"
    for ln in driver.read_lines(results):
        if ln.get("sending") != sending or ln.get("kind") != want:
            continue
        if "answers" in ln:
            out[ln["unit"]] = ln["answers"]["V0"]
        else:
            out.setdefault(ln["unit"], None)
    return out


#: guard (a): the largest share of states whose answer fails the diagnostics, overall and in any one class
MAX_DIAG_FAIL = 0.05


def diag_guard(
    map_rows: Sequence[Mapping[str, Any]], answers: Mapping[str, Mapping[str, Any] | None]
) -> str:
    """'' when no more than MAX_DIAG_FAIL of the states (overall and per class) fail label_mass / argmax_is_label,
    else the failing shares (review A2 / A4: an instrument fault must never read as d3's accuracy)."""
    tot: Counter[str] = Counter()
    bad: Counter[str] = Counter()
    for m in map_rows:
        a = answers.get(m["unit"])
        if a is None:
            continue
        for key in ("all", m["cls"]):
            tot[key] += 1
            lm, am = a.get("label_mass"), a.get("argmax_is_label")
            bad[key] += (
                a.get("p_yes") is None or lm is None or am is not True or float(lm) < MIN_LABEL_MASS
            )
    over = {
        k: round(bad[k] / tot[k], 4)
        for k in sorted(tot)
        if tot[k] and bad[k] / tot[k] > MAX_DIAG_FAIL
    }
    return "" if not over else ", ".join(f"{k} {v}" for k, v in over.items())


_FUTILE = re.compile(r"nearest to passing: t_clear (\d\.\d\d), where (G\S+) is")


def futility_cluster_confirmed(rule: Any, rows: Sequence[Mapping[str, Any]], futile: str) -> bool:
    """Review A6: a futility FAIL stands only when the answer-cluster bootstrap also reads the named gate MISSED at
    the named grid value; otherwise the stage-0 result is NO READING (c)."""
    m = _FUTILE.search(futile or "")
    if m is None:
        return False
    t, gid = float(m.group(1)), m.group(2)
    for g, _w, b in cluster_guard(rule, rows, t):
        if g == gid:
            return b == "MISSED"
    return False


def _map(run: Path) -> list[dict[str, Any]]:
    return [
        json.loads(x)
        for x in jsonl_lines(
            (run / "local-only" / "stage0" / "map.jsonl").read_text(encoding="utf-8")
        )
        if x.strip()
    ]


def stage0_result(
    rule: Any, mrows: Sequence[Mapping[str, Any]], answers: Mapping[str, Any]
) -> dict[str, Any]:
    """The stage-0 result on one answer set: guards first (review A2), then the fit and its cluster-confirmed
    futility (review A6). Raises Refused on a guard (NO READING (a))."""
    missing = sum(1 for m in mrows if m["unit"] not in answers)
    if missing:
        raise Refused(
            f"{missing} stage-0 states have no result line: resume the supportq leg first"
        )
    rows, c = sentence_rows(mrows, answers)
    if c.get("request_errors"):
        raise Refused(
            f"{c['request_errors']} stage-0 states have no answer (a request error left): NO READING (a)"
        )
    bad = diag_guard(mrows, answers)
    if bad:
        raise Refused(f"guard (a) diagnostics: {bad}: NO READING (a), futility is not read")
    doc = {**fit_doc(rule, rows), "state_counts": c}
    doc["futility_cluster_confirmed"] = (
        futility_cluster_confirmed(rule, rows, doc["futile"]) if doc["futile"] else None
    )
    if doc["futile"] and not doc["futility_cluster_confirmed"]:
        doc["verdict_stage0"] = "NO READING (c): futility not confirmed by the cluster bootstrap"
    elif doc["futile"]:
        doc["verdict_stage0"] = "FAIL (futility, cluster-confirmed)"
    elif doc["off_grid"]:
        doc["verdict_stage0"] = "NO READING (c): off the grid"
    else:
        doc["verdict_stage0"] = "FIT ON THE GRID"
    return doc


def _fit_key(doc: Mapping[str, Any]) -> tuple[Any, ...]:
    """What the stage-0 repeat must reproduce: the verdict, the cut-off and the futility state (re-review r3 r1: the
    band's edges move under real drift without moving t_clear; the band is printed report-only)."""
    return (doc["verdict_stage0"], doc["t_clear"], bool(doc["futile"]))


def same_identity(first_results: Path, repeat_results: Path) -> bool:
    """Re-review r3 r2 (PLANE.24): the repeat leg's identity at its start and end equals the first leg's."""

    def ids(res: Path) -> tuple[Any, Any]:
        legs = driver.read_lines(res.parent / "legs.jsonl")
        opened = [ln.get("identity_start") for ln in legs if ln.get("event") == "open"]
        closed = [ln.get("identity_end") for ln in legs if ln.get("event") == "close"]
        return (opened[0] if opened else None, closed[-1] if closed else None)

    a, b = ids(first_results), ids(repeat_results)
    # EVAL.34 (owner R-146-32): the same MODEL (root and settings) at all four ends; an engine-build move is report-only
    return None not in (*a, *b) and all(decide_same_model(a[0], x) for x in (a[1], b[0], b[1]))


def repeat_sentences(
    map_rows: Sequence[Mapping[str, Any]], share: float = REPEAT_SHARE
) -> set[str]:
    """The seeded stage-0 repeat slice, drawn by SENTENCE (review N2): every state of a drawn sentence is re-sent."""
    return {
        str(m["sentence"])
        for m in map_rows
        if S.unit_hash(SEED, "repeat", str(m["sentence"])) < share
    }


def cmd_repeat_units(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    mrows = _map(run)
    pick = repeat_sentences(mrows)
    want = {m["unit"] for m in mrows if m["sentence"] in pick}
    src = run / "local-only" / "stage0" / "units.jsonl"
    rows = [json.loads(x) for x in jsonl_lines(src.read_text(encoding="utf-8")) if x.strip()]
    out = [r for r in rows if r["unit"] in want]
    data = _jsonl_bytes(out)
    (run / "local-only" / "stage0" / "repeat-units.jsonl").write_bytes(data)
    by = Counter(m["cls"] for m in mrows if m["sentence"] in pick and m["unit"].endswith(".0"))
    print(
        f"oi1108 repeat-units: sentences {len(pick)} states {len(out)} by class {dict(sorted(by.items()))} sha256 {sha256_bytes(data)}"
    )
    return EXIT_OK


def cmd_fit(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    mrows = _map(run)
    rule = score.load_rule()
    first = read_answers(Path(a.results).resolve())
    doc = stage0_result(rule, mrows, first)
    if a.repeat_results:
        if not same_identity(Path(a.results).resolve(), Path(a.repeat_results).resolve()):
            raise Refused("the repeat leg's engine identity is not the first leg's: NO READING (a)")
        rep = {
            u: v for u, v in read_answers(Path(a.repeat_results).resolve()).items() if v is not None
        }
        # review N2: substitute the repeated answers into the FULL set and compare the fit; never re-fit a subset
        again = stage0_result(rule, mrows, {**first, **rep})
        doc["repeat"] = {
            "states": len(rep),
            "result": _fit_key(again),
            "band_report_only": again["band"],
            "same": _fit_key(again) == _fit_key(doc),
        }
    data = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode("utf-8")
    Path(a.out).resolve().write_bytes(data)
    same = doc.get("repeat", {}).get("same")
    print(
        f"oi1108 fit: {doc['verdict_stage0']} t_clear {doc['t_clear']} repeat_same {same} sha256 {sha256_bytes(data)}"
    )
    return EXIT_OK


# ------------------------------------------------------------------------------------------------ C3 / C4 (synthesized)

#: the planned sizes: DEV = stage 0 (counts/stage0.json), HELD-OUT = the PREREG's targets
DEV_SIZES = {
    "supported": 631,
    "natural_unsupported": 51,
    "clause_fused": 45,
    "number_swap": 64,
    "cite_swap": 64,
}
HELDOUT_SIZES = {
    "supported": 150,
    "natural_unsupported": 100,
    "clause_fused": 64,
    "number_swap": 64,
    "cite_swap": 64,
}
PER_CLUSTER = 10

#: an arm's synthesized d3 behaviour per split: (P(a supported sentence is near-certain yes),
#: P(an unsupported one is graded 0.5-0.97), P(an unsupported one is near-certain yes))
Behaviour = tuple[float, float, float]


def synth_rows(
    sizes: Mapping[str, int], rng: random.Random, beh: Behaviour, *, prefix: str
) -> list[dict[str, Any]]:
    """Synthesized d3 OUTPUTS (R-139-13), never altered inputs. Supported: p 0.999 with probability beh[0], else
    uniform below 0.95. Unsupported: uniform in [0.5, 0.97) with probability beh[1], p 0.999 with probability beh[2],
    else uniform below 0.5. Clusters of PER_CLUSTER sentences mix classes, as answers do."""
    pos_hi, neg_graded, neg_top = beh
    rows = []
    i = 0
    for cls, n in sorted(sizes.items()):
        pos = cls == "supported"
        for _ in range(n):
            x = rng.random()
            if pos:
                p = 0.999 if x < pos_hi else rng.random() * 0.95
            elif x < neg_top:
                p = 0.999
            elif x < neg_top + neg_graded:
                p = 0.5 + rng.random() * 0.47
            else:
                p = rng.random() * 0.5
            rows.append(
                {
                    "id": f"{prefix}{i:05d}",
                    "cls": cls,
                    "gold": int(pos),
                    "cluster": "",
                    "p": p,
                    "label_mass": 1.0,
                    "argmax_is_label": True,
                }
            )
            i += 1
    rng.shuffle(rows)
    for j, r in enumerate(rows):
        r["cluster"] = f"{prefix}c{j // PER_CLUSTER:04d}"
    return rows


def _context(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n2 = -(-len(rows) // 10)
    return {
        "identity_start": {"root": "synthetic"},
        "identity_end": {"root": "synthetic"},
        "request_errors": 0,
        "reader_agreement": 0.97,
        "second_calls": [dict(r) for r in list(rows)[:n2]],
        "variant_calls": [],
    }


GOOD: Behaviour = (0.60, 0.15, 0.01)
#: arm name -> (DEV behaviour, HELD-OUT behaviour, the verdict the arm must read)
ARMS: dict[str, tuple[Behaviour, Behaviour, str]] = {
    "known_good": (GOOD, GOOD, "PASS"),
    # the known-worse: the same DEV, but on held-out d3 says a near-certain yes to 30 % of not-S sentences
    "known_worse_heldout_clears_30pct_not_S": (GOOD, (0.60, 0.15, 0.30), "FAIL"),
    # report-only: d3 near-certain yes on 5 % of not-S everywhere (no threshold can separate them): the rule's floor
    "report_only_top_end_5pct_not_S": ((0.60, 0.10, 0.05), (0.60, 0.10, 0.05), "report"),
}


def c3(
    deviations: Sequence[float],
    *,
    reps: int,
    seed: int = 0,
    drift_reps: int = 200,
    boot_reps: int = BOOT_REPS,
) -> dict[str, Any]:
    rule = score.load_rule()
    out: dict[str, Any] = {}
    for arm, (dev_b, ho_b, _want) in ARMS.items():
        verdicts: Counter[str] = Counter()
        first: dict[str, Any] | None = None
        for k in range(reps):
            rng = random.Random(f"{seed}:{arm}:{k}")
            dev = synth_rows(DEV_SIZES, rng, dev_b, prefix="d")
            ho = synth_rows(HELDOUT_SIZES, rng, ho_b, prefix="h")
            fit = trial(rule).fit(dev)
            res = reading(
                rule,
                ho,
                fit,
                deviations,
                context=_context(ho),
                reps=drift_reps,
                boot_reps=boot_reps,
            )
            verdicts[res["verdict"]] += 1
            if first is None:
                first = {k2: v for k2, v in res.items() if k2 != "guards"}
        out[arm] = {"replicates": reps, "verdicts": dict(sorted(verdicts.items())), "first": first}
    out["P_same_known_good_PASS"] = round(out["known_good"]["verdicts"].get("PASS", 0) / reps, 4)
    out["P_same_known_worse_FAIL"] = round(
        out["known_worse_heldout_clears_30pct_not_S"]["verdicts"].get("FAIL", 0) / reps, 4
    )
    out["sizes"] = {"dev": DEV_SIZES, "heldout": HELDOUT_SIZES, "per_cluster": PER_CLUSTER}
    out["behaviours"] = {k: [list(v[0]), list(v[1]), v[2]] for k, v in ARMS.items()}
    out["rule_sha256"] = score.RULE_SHA256
    return out


def cmd_c3(a: argparse.Namespace) -> int:
    devs = score.load_deviations(Path(a.deviations), a.deviations_sha256)
    doc = c3(devs, reps=a.reps)
    data = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode("utf-8")
    Path(a.out).resolve().write_bytes(data)
    worse = "known_worse_heldout_clears_30pct_not_S"
    c1 = c1_irrelevance(devs)
    for line in (
        f"oi1108 c3 known_good replicate 0 whole-rule verdict {doc['known_good']['first']['verdict']}",
        f"oi1108 c3 known_worse replicate 0 whole-rule verdict {doc[worse]['first']['verdict']}",
        f"oi1108 c4 p_same_known_good={doc['P_same_known_good_PASS']} over {a.reps} replicates",
        f"oi1108 c4 p_same_known_worse={doc['P_same_known_worse_FAIL']} over {a.reps} replicates",
        f"oi1108 c4 report-only top-end-5pct arm verdicts {doc['report_only_top_end_5pct_not_S']['verdicts']}",
        f"oi1108 c1 shuffle+relabel+passage-order same verdict and gate states {c1}",
        f"oi1108 c3 json sha256 {sha256_bytes(data)}",
    ):
        print(line)
    return EXIT_OK


def c1_irrelevance(deviations: Sequence[float]) -> bool:
    """C1: rows shuffled, sentence and cluster ids relabelled, and each sentence's states in reversed order (the max
    cannot see passage order) read the same verdict and gate states as the original."""
    rule = score.load_rule()
    rng = random.Random("c1")
    dev = synth_rows(DEV_SIZES, rng, GOOD, prefix="d")
    ho = synth_rows(HELDOUT_SIZES, rng, GOOD, prefix="h")
    fit = trial(rule).fit(dev)
    base = reading(rule, ho, fit, deviations, context=_context(ho), reps=50, boot_reps=500)
    # states: two per sentence, the max carried by one of them; reversed order must give the same rows
    m = [
        {
            "unit": f"{r['id']}.{i}",
            "sentence": r["id"],
            "cls": r["cls"],
            "gold": r["gold"],
            "cluster": r["cluster"],
        }
        for r in ho
        for i in (0, 1)
    ]
    ans = {
        f"{r['id']}.0": {"p_yes": r["p"], "label_mass": 1.0, "argmax_is_label": True} for r in ho
    }
    ans.update(
        {
            f"{r['id']}.1": {"p_yes": r["p"] / 2, "label_mass": 1.0, "argmax_is_label": True}
            for r in ho
        }
    )
    fwd, _ = sentence_rows(m, ans)
    rev, _ = sentence_rows(list(reversed(m)), ans)
    ren = {r["cluster"]: f"z{i:04d}" for i, r in enumerate(sorted(ho, key=lambda r: r["cluster"]))}
    moved = [{**r, "id": "x" + r["id"], "cluster": ren[r["cluster"]]} for r in rev]
    random.Random("c1-shuffle").shuffle(moved)
    other = reading(rule, moved, fit, deviations, context=_context(moved), reps=50, boot_reps=500)

    def sig(res: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            res["verdict"],
            tuple((g["gid"], g["k"], g["n"], g["wilson"], g["bootstrap"]) for g in res["gates"]),
        )

    return [r["p"] for r in fwd] == [r["p"] for r in sorted(rev, key=lambda r: r["id"])] and sig(
        base
    ) == sig(other)


def c3_real(
    rule: Any,
    map_rows: Sequence[Mapping[str, Any]],
    first: Mapping[str, Mapping[str, Any] | None],
    second: Mapping[str, Mapping[str, Any] | None],
    legs: Sequence[Mapping[str, Any]],
    deviations: Sequence[float],
    *,
    reader_agreement: float,
    plant_share: float = 0.50,
) -> dict[str, Any]:
    """Review A1: C3 on REAL stage-0 outputs. The stage-0 sentences are halved by a seeded hash of their answer
    cluster; the T1-SITE cut-off is fitted on half 0 and the WHOLE rule (drift guard, reading guards with the
    leg's identity and the repeat slice, cluster guard) is read on half 1 (the known-good line), then on the same
    half-1 outputs with ``plant_share`` of its not-S sentences set to a near-certain yes (R-139-13: a worse OUTPUT
    planted into real outputs; the known-worse line)."""
    rows, _c = sentence_rows(map_rows, first)
    rep = {u: v for u, v in second.items() if v is not None}
    rep_sent = {m["sentence"] for m in map_rows if m["unit"] in rep}
    # review N2: whole repeated sentences, their row re-taken over ALL their states with the repeat answers in place
    full_rep, _ = sentence_rows(map_rows, {**first, **rep})
    rep_rows = [r for r in full_rep if r["id"] in rep_sent]
    half = {
        r["id"]: int(sha256_bytes(f"{SEED}:half:{r['cluster']}".encode())[:8], 16) % 2 for r in rows
    }
    dev = [r for r in rows if half[r["id"]] == 0]
    ho = [r for r in rows if half[r["id"]] == 1]
    ho_ids = {r["id"] for r in ho}
    opened = [ln for ln in legs if ln.get("event") == "open"]
    closed = [ln for ln in legs if ln.get("event") == "close"]
    ctx = {
        "identity_start": opened[0].get("identity_start") if opened else None,
        "identity_end": closed[-1].get("identity_end") if closed else None,
        "request_errors": sum(1 for m in map_rows if first.get(m["unit"]) is None),
        "reader_agreement": reader_agreement,
        "second_calls": [r for r in rep_rows if r["id"] in ho_ids],
        "variant_calls": [],
    }
    fit = trial(rule).fit(dev)
    good = reading(rule, ho, fit, deviations, context=ctx)
    rng = random.Random(f"{SEED}:plant")
    planted = [dict(r) for r in ho]
    for r in planted:
        if r["gold"] == 0 and rng.random() < plant_share:
            r["p"] = 0.999
    bad = reading(rule, planted, fit, deviations, context={**ctx, "second_calls": []}, strict=False)
    return {
        "dev_by_class": dict(sorted(Counter(r["cls"] for r in dev).items())),
        "heldout_by_class": dict(sorted(Counter(r["cls"] for r in ho).items())),
        "fit": fit_doc(rule, dev),
        "known_good": good,
        "known_worse_planted": bad,
    }


def r7_agreement(assemble: Path) -> float:
    """Round 7's measured reader agreement, read from its assemble.json (never a typed literal; review m1)."""
    doc = json.loads(Path(assemble).read_text(encoding="utf-8"))
    val = doc.get("score", {}).get("agreement")
    if isinstance(val, bool) or not isinstance(val, int | float):
        raise Refused(f"{assemble}: no score.agreement")
    return float(val)


def cmd_c3_real(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    mrows = _map(run)
    res = Path(a.results).resolve()
    if not same_identity(res, Path(a.repeat_results).resolve()):
        raise Refused("the repeat leg's engine identity is not the first leg's: NO READING (a)")
    legs = driver.read_lines(res.parent / "legs.jsonl")
    devs = score.load_deviations(Path(a.deviations), a.deviations_sha256)
    doc = c3_real(
        score.load_rule(),
        mrows,
        read_answers(res),
        read_answers(Path(a.repeat_results).resolve()),
        legs,
        devs,
        reader_agreement=r7_agreement(Path(a.r7_assemble)),
    )
    data = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode("utf-8")
    Path(a.out).resolve().write_bytes(data)
    print(f"oi1108 c3-real known_good half-split whole-rule verdict {doc['known_good']['verdict']}")
    print(
        f"oi1108 c3-real known_worse planted whole-rule verdict {doc['known_worse_planted']['verdict']}"
    )
    print(f"oi1108 c3-real json sha256 {sha256_bytes(data)}")
    return EXIT_OK


def c3_real_power(
    rule: Any,
    map_rows: Sequence[Mapping[str, Any]],
    deviations: Sequence[float],
    *,
    reps: int,
    plant_shares: Sequence[float] = (0.30, 0.50),
) -> dict[str, Any]:
    """Review N1: c3-real's own power, zero cost: synthesized per-STATE d3 outputs (GOOD behaviour per sentence, the
    max carried by its first state, the others lower) over the REAL stage-0 map's classes and clusters, the repeat
    leg equal to the first, then c3_real. Returns P(PASS | good) and P(FAIL | planted) per plant share."""
    legs = [
        {"event": "open", "identity_start": {"root": "s"}},
        {"event": "close", "identity_end": {"root": "s"}},
    ]
    pick = repeat_sentences(map_rows)
    out: dict[str, Any] = {}
    for share in plant_shares:
        good_v: Counter[str] = Counter()
        bad_v: Counter[str] = Counter()
        for k in range(reps):
            rng = random.Random(f"power:{share}:{k}")
            sent_p: dict[str, float] = {}
            first: dict[str, dict[str, Any]] = {}
            for m in map_rows:
                sid = m["sentence"]
                if sid not in sent_p:
                    sent_p[sid] = synth_rows({m["cls"]: 1}, rng, GOOD, prefix="x")[0]["p"]
                p = sent_p[sid] if m["unit"].endswith(".0") else sent_p[sid] * rng.random()
                first[m["unit"]] = {"p_yes": p, "label_mass": 1.0, "argmax_is_label": True}
            second = {u: v for u, v in first.items() if u.rsplit(".", 1)[0] in pick}
            doc = c3_real(
                rule,
                map_rows,
                first,
                second,
                legs,
                deviations,
                reader_agreement=0.97,
                plant_share=share,
            )
            good_v[doc["known_good"]["verdict"]] += 1
            bad_v[doc["known_worse_planted"]["verdict"]] += 1
        out[f"plant_{share:.2f}"] = {
            "known_good": dict(sorted(good_v.items())),
            "planted": dict(sorted(bad_v.items())),
            "P_PASS_good": round(good_v.get("PASS", 0) / reps, 4),
            "P_FAIL_planted": round(bad_v.get("FAIL", 0) / reps, 4),
        }
    return out


def cmd_c3_real_power(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    devs = score.load_deviations(Path(a.deviations), a.deviations_sha256)
    doc = c3_real_power(score.load_rule(), _map(run), devs, reps=a.reps)
    for k, v in doc.items():
        print(
            f"oi1108 c3-real power {k}: P(PASS | good)={v['P_PASS_good']} P(FAIL | planted)={v['P_FAIL_planted']} "
            f"good {v['known_good']} planted {v['planted']} reps {a.reps}"
        )
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("stage0")
    p.add_argument("--r7-run-root", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--path-from")
    p.add_argument("--path-to")
    p = sub.add_parser("fit")
    p.add_argument("--run", required=True)
    p.add_argument("--results", required=True)
    p.add_argument("--repeat-results")
    p.add_argument("--out", required=True)
    p = sub.add_parser("repeat-units")
    p.add_argument("--run", required=True)
    p = sub.add_parser("c3-real-power")
    p.add_argument("--run", required=True)
    p.add_argument("--deviations", required=True)
    p.add_argument("--deviations-sha256", required=True)
    p.add_argument("--reps", type=int, default=100)
    p = sub.add_parser("c3")
    p.add_argument("--deviations", required=True)
    p.add_argument("--deviations-sha256", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--reps", type=int, default=200)
    p = sub.add_parser("c3-real")
    p.add_argument("--run", required=True)
    p.add_argument("--results", required=True)
    p.add_argument("--deviations", required=True)
    p.add_argument("--deviations-sha256", required=True)
    p.add_argument("--repeat-results", required=True)
    p.add_argument("--r7-assemble", required=True)
    p.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        return {
            "stage0": cmd_stage0,
            "fit": cmd_fit,
            "repeat-units": cmd_repeat_units,
            "c3": cmd_c3,
            "c3-real": cmd_c3_real,
            "c3-real-power": cmd_c3_real_power,
        }[a.cmd](a)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "build_stage0",
    "cluster_guard",
    "fit_doc",
    "reading",
    "sentence_rows",
    "site_state",
    "trial",
]
