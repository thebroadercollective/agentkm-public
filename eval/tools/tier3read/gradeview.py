"""OI-744 step B — the TIER-3 CITED-VIEW GRADING FORK (PLAN-oi744-r4 section 5 "G grading"; forked from claimvalue.grade_view /
kit; graded by oi537-grader-opus — Opus 5.5 only, R-136-71). Pure; tested; no DB, no model.

UNIT. One per ON-answer SENTENCE that cites >= 1 DIGEST block (G-FAITH: "raw grader-UNSUPPORTED share of the digest-cited ON
sentences"). The grader sees the sentence (its markers renumbered 1..k locally) and EVERY entry the sentence cites, each as RAW
text — a digest renders as its RAW CHUNK TEXT (never the machine notes: invariant 1, the raw passage is the evidence of record), a
tier-1 chunk as its text, a page as the markdown the composer saw. Label: ``supported`` | ``unsupported`` | ``not_a_claim``
(excluded). A sentence's class set = the classes of its digest cites (question language x the digest chunk's language); a
multi-class sentence contributes its one label once per class.
VIEWS. ``ON`` shows each digest's TRUE raw chunk; ``ON-MISMATCH`` shows, for each digest, the raw chunk the POOLED cross-question
rotation (tier3read.seams.pooled_rotation over the run's digest chunks, qid order) points at — the answer is the ON answer,
untouched (REPORT section 2). The two views never share a shard (the same sentence appears in both).
PROBES + CANARIES (CANARIES FIRST, gradekit.shard_budget): ``probe`` = a REAL digest-cited sentence of one question shown beside a
single raw passage from ANOTHER question's digests (the pooled rotation target) -> must read ``unsupported`` (PROBE_N 20 per view
set; the rule's NO READING floor PROBE_MIN 17); ``canary_s`` = a sentence copied VERBATIM out of a raw passage shown beside that
passage -> must read ``supported``. Both sit at the front of their shard.
SENTENCES. :func:`split_sentences` is whitespace-CODEPOINT-blind (R-136-37 / TEST CARD C1): CRLF folds to LF, every split uses
``\\s`` (U+00A0, U+2009, U+3000, TAB included), leading marker groups re-attach to the previous sentence; :func:`c1_whitespace_audit`
proves it on real answers.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gradekit import shard_budget as SB  # noqa: E402

from km.common.jsonl import jsonl_lines  # noqa: E402
from tier3read import record as R  # noqa: E402
from tier3read.seams import pooled_rotation  # noqa: E402

MARKER = re.compile(r"\[(\d+)\]")
DOUBLE = re.compile(r"\[\[[^\[\]]*\]\]")
_LEAD_MARKERS = re.compile(r"^((?:\[\d+\]\s*)+)")
_SPLIT = re.compile(r"(?<=[.!?…。！？])\s+")
_BULLET = re.compile(r"^\s*(?:[-*•>]|#{1,6}|\d+[.)])\s+")
LABELS = ("supported", "unsupported", "not_a_claim")
PROBE_N = 20
CANARY_S_PER_SHARD = 2
CATCH_FLOOR = 0.70
RUBRIC_REL = "eval/packs/tier3read/rubric-grader-t3.md"


def _gid(salt: str, *parts: object) -> str:
    return hashlib.sha256("|".join([salt, *map(str, parts)]).encode()).hexdigest()[:24]


def split_sentences(text: str) -> list[str]:
    """Sentences of an answer body, markers kept. Whitespace-codepoint-blind (CRLF, U+00A0 / U+2009 / U+3000 / TAB)."""
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _BULLET.sub("", line).strip()
        if not line:
            continue
        for piece in _SPLIT.split(line):
            piece = piece.strip()
            if not piece:
                continue
            m = _LEAD_MARKERS.match(piece)
            if m and out:
                out[-1] = out[-1] + " " + m.group(1).strip()
                piece = piece[m.end() :].strip()
                if not piece:
                    continue
            out.append(piece)
    return out


def sentence_cites(sentence: str) -> list[int]:
    return list(dict.fromkeys(int(m.group(1)) for m in MARKER.finditer(DOUBLE.sub(" ", sentence))))


def _norm_ws(s: str) -> str:
    return " ".join(s.split())


def answer_units(
    row: Mapping[str, Any],
    qlang: str,
    raw_of: Callable[[str, str], str],
    *,
    treat_all_chunks: bool = False,
) -> list[dict[str, Any]]:
    """The grading units of ONE ON-arm row. ``raw_of(qid, chunk)`` = the raw text shown for a digest chunk (the TRUE raw text
    for view ON, the rotated target's for ON-MISMATCH). ``treat_all_chunks`` (C1 audit on rows-off answers with no digest)
    makes every cited chunk play the digest role. -> [{sid, statement, cited:[{id, source, text}], classes, digests}]."""
    rl = R.roles(row)
    texts = row.get("raw_text") or {}
    pages = {
        int(b["cite_id"]): str(b.get("text") or "") for b in row["blocks"] if b["kind"] == "page"
    }
    titles = {int(b["cite_id"]): str(b.get("title") or "") for b in row["blocks"]}
    units: list[dict[str, Any]] = []
    for sid, s in enumerate(split_sentences(R.body(row))):
        cites = [c for c in sentence_cites(s) if c in rl]
        dig = [
            c
            for c in cites
            if rl[c]["role"] == "digest" or (treat_all_chunks and rl[c]["role"] == "tier1")
        ]
        if not dig:
            continue
        local = {c: k for k, c in enumerate(cites, start=1)}
        cited = []
        for c in cites:
            role = rl[c]["role"]
            if c in dig:
                txt = raw_of(str(row["qid"]), rl[c]["ref"])
            elif role == "page":
                txt = pages.get(c, "")
            else:
                txt = texts.get(rl[c]["ref"], "")
            cited.append({"id": local[c], "source": titles.get(c, ""), "text": txt})
        statement = MARKER.sub(lambda m, loc=local: f"[{loc.get(int(m.group(1)), 0)}]", s)
        units.append(
            {
                "sid": sid,
                "statement": statement,
                "cited": cited,
                "classes": sorted({R.pclass(qlang, str(rl[c]["lang"] or "und")) for c in dig}),
                "digests": [rl[c]["ref"] for c in dig],
            }
        )
    return units


def digest_pool(rows: Sequence[Mapping[str, Any]]) -> list[tuple[str, list[str], dict[str, str]]]:
    """(qid, digest chunks in cite order, {chunk: doc}) per ON row with >= 1 digest — the pooled rotation's input."""
    out = []
    for r in rows:
        dig = list(dict.fromkeys(r.get("digest_chunks") or []))
        if dig:
            meta = r.get("chunk_meta") or {}
            out.append((str(r["qid"]), dig, {c: str(meta[c]["doc_id"]) for c in dig}))
    return out


def raw_lookup(rows: Sequence[Mapping[str, Any]], view: str) -> Callable[[str, str], str]:
    texts: dict[str, str] = {}
    for r in rows:
        texts.update(r.get("raw_text") or {})
    if view == "ON":
        return lambda _q, c: texts[c]
    if view == "ON-MISMATCH":
        rot = pooled_rotation(digest_pool(rows))
        return lambda q, c: texts[rot[(q, c)]]
    raise ValueError(f"unknown view {view!r}")


def verbatim_sentence(text: str, min_words: int = 8) -> str | None:
    for s in split_sentences(text):
        if len(s.split()) >= min_words and not MARKER.search(s):
            return s
    return None


def admissible_targets(
    questions: Sequence[tuple[str, Sequence[str], Mapping[str, str]]],
) -> dict[tuple[str, str], list[str]]:
    """Every admissible cross-question target of each (qid, passage), in the pooled rotation's own search order (questions
    from i+1 onward, cyclic; within a question from index j mod n), de-duplicated. Element 0 IS seams.pooled_rotation's target
    (pinned by test); probes that re-use a candidate take the next element (G3SB pilot review MINOR-1)."""
    qs = sorted(questions, key=lambda x: x[0])
    doc: dict[str, str] = {}
    for _q, _p, d in qs:
        doc.update(d)
    out: dict[tuple[str, str], list[str]] = {}
    for i, (qid, mapped, _d) in enumerate(qs):
        own = set(mapped)
        own_docs = {doc[c] for c in mapped}
        for j, c in enumerate(mapped):
            ts: list[str] = []
            for step in range(1, len(qs)):
                nxt = qs[(i + step) % len(qs)][1]
                for k in range(len(nxt)):
                    cand = nxt[(j + k) % len(nxt)]
                    if cand not in own and doc[cand] not in own_docs and cand not in ts:
                        ts.append(cand)
            out[(qid, c)] = ts
    return out


def probe_candidates(
    rows: Sequence[Mapping[str, Any]], qlang_of: Mapping[str, str]
) -> list[tuple[str, int, str, dict[str, Any]]]:
    """(qid, sid, digest chunk, unit) per digest cite of every digest-cited sentence — the probe draw's population."""
    texts: dict[str, str] = {}
    for r in rows:
        texts.update(r.get("raw_text") or {})
    cands = []
    for r in rows:
        for u in answer_units(r, qlang_of[str(r["qid"])], lambda _q, c: texts[c]):
            for d in u["digests"]:
                cands.append((str(r["qid"]), u["sid"], d, u))
    return cands


def build_probes(
    rows: Sequence[Mapping[str, Any]], qlang_of: Mapping[str, str], salt: str
) -> list[dict[str, Any]]:
    """PROBE_N gross-wrong units: a real digest-cited sentence of question A beside the raw passage the pooled rotation sends
    A's digest to (another question, none of A's documents). Seeded. With >= PROBE_N candidates: a sample without replacement
    (unchanged). With fewer (G3SB pilot review MINOR-1: ~25 digest-cited sentences expected at 10 questions, the floor sat at the
    expectation): every candidate in a seeded order, then again, the m-th re-use of a candidate shown beside its m-th
    admissible cross-question target — never the same (sentence, passage) pair twice. Refuses (ValueError naming the counts)
    only when the distinct (candidate, target) pairs number fewer than PROBE_N."""
    texts: dict[str, str] = {}
    for r in rows:
        texts.update(r.get("raw_text") or {})
    targets = admissible_targets(digest_pool(rows))
    cands = probe_candidates(rows, qlang_of)
    rng = random.Random(f"{salt}|probes")
    if len(cands) >= PROBE_N:
        pick = [(c, 0) for c in rng.sample(cands, PROBE_N)]
    else:
        pairs = sum(len(targets[(q, d)]) for q, _s, d, _u in cands)
        if pairs < PROBE_N:
            raise ValueError(
                f"only {len(cands)} probe candidates with {pairs} distinct (candidate, target) pairs (want {PROBE_N})"
            )
        order = rng.sample(cands, len(cands))
        pick = []
        m = 0
        while len(pick) < PROBE_N:
            for c in order:
                if m < len(targets[(c[0], c[2])]) and len(pick) < PROBE_N:
                    pick.append((c, m))
            m += 1
    out = []
    for (q, sid, d, u), m in pick:
        st = MARKER.sub("[1]", DOUBLE.sub(" ", u["statement"]))
        out.append(
            {
                "kind": "probe",
                "qid": q,
                "sid": sid,
                "statement": st,
                "cited": [{"id": 1, "source": "", "text": texts[targets[(q, d)][m]]}],
                "classes": u["classes"],
                "reuse": m,
            }
        )
    return out


def build_canaries(rows: Sequence[Mapping[str, Any]], n: int, salt: str) -> list[dict[str, Any]]:
    """``n`` supported canaries: a sentence copied verbatim out of a raw digest passage, shown beside that passage."""
    texts: dict[str, str] = {}
    owner: dict[str, str] = {}
    for r in rows:
        for c in r.get("digest_chunks") or []:
            texts[c] = (r.get("raw_text") or {}).get(c, "")
            owner.setdefault(c, str(r["qid"]))
    cands = [(c, s) for c in sorted(texts) if (s := verbatim_sentence(texts[c]))]
    if len(cands) < n:
        raise ValueError(f"only {len(cands)} canary passages (want {n})")
    rng = random.Random(f"{salt}|canaries")
    return [
        {
            "kind": "canary_s",
            "qid": owner[c],
            "chunk": c,
            "statement": s + " [1]",
            "cited": [{"id": 1, "source": "", "text": texts[c]}],
        }
        for c, s in rng.sample(cands, n)
    ]


def _line(gid: str, question: str, u: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(
            {
                "grading_id": gid,
                "question": question,
                "statement": u["statement"],
                "cited": u["cited"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    ).encode("utf-8")


PROMPT = (
    "You are ONE grader lane (shard {shard}, view set {vset}) for the OI-744 tier-3 reading (owner R-136-71: Opus 5.5).\n"
    "Your tools are Read and Write ONLY. Read exactly the two files below and Write exactly the one output path; open, list\n"
    "or search nothing else.\n\n"
    "1. Read the RUBRIC in full first (sha256 {rubric_sha}):\n   {rubric}\n"
    "2. Read your SHARD (JSONL, {n} units, one per line):\n   {shard_path}\n"
    "3. Write your OUTPUT (JSONL, exactly one object per unit, same order):\n   {out}\n"
    '   Each object: {{"grading_id": <copied verbatim>, "label": "supported" | "unsupported" | "not_a_claim"}}.\n'
    "4. Hand back COUNTS ONLY: units, graded, refused. Never a label, an id, a statement or any text from the shard.\n"
)


def stage(
    rows: Sequence[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    views: Sequence[str],
    out_dir: Path,
    rubric: Path,
    salt: str,
    *,
    budget: int = SB.BYTE_BUDGET,
) -> dict[str, Any]:
    """Build every view's units + PROBE_N probes + canaries, pack by BYTES (shard_budget.pack_by_bytes), canaries FIRST, run
    shard_budget.preflight IN MEMORY, then write shards / prompts / registry under ``out_dir`` (must sit under local-only/)."""
    if "local-only" not in out_dir.parts:
        raise ValueError(f"{out_dir}: grading files carry text and must sit under local-only/")
    on_rows = [r for r in rows if r["arm"] == "ON"]
    qlang = {q: str(v["language"]) for q, v in pack.items()}
    rubric_bytes = rubric.read_bytes()
    rubric_sha = hashlib.sha256(rubric_bytes).hexdigest()
    registry: dict[str, Any] = {}
    shards: dict[str, list[bytes]] = {}
    prompts: dict[str, str] = {}
    canary_flag: dict[bytes, bool] = {}
    n_cands: dict[str, int] = {}
    cocite: dict[str, int] = {}
    for view in views:
        raw_of = raw_lookup(on_rows, view)
        items: list[tuple[str, int]] = []
        lines: dict[str, bytes] = {}
        for r in on_rows:
            q = str(r["qid"])
            for u in answer_units(r, qlang[q], raw_of):
                # MINOR-5 (ledger P3 instrumented): a unit whose sentence ALSO cites a non-digest block (a tier-1 chunk or a
                # page) is supported if either supports it, so a mismatched digest can be rescued there — counted per view
                cocite[view] = cocite.get(view, 0) + int(len(u["cited"]) > len(u["digests"]))
                gid = _gid(salt, view, q, u["sid"])
                lines[gid] = _line(gid, pack[q]["question"], u)
                items.append((gid, len(lines[gid]) + 1))
                registry[gid] = {
                    "view": view,
                    "qid": q,
                    "sid": u["sid"],
                    "kind": "unit",
                    "classes": u["classes"],
                }
        n_cands[view] = len(probe_candidates(on_rows, qlang))
        probes = build_probes(on_rows, qlang, f"{salt}|{view}")
        fixed_guess = len(PROMPT) + 400 + len(rubric_bytes)
        can_lines: list[tuple[str, bytes]] = []
        for i, p in enumerate(probes):
            gid = _gid(salt, view, "probe", i)
            can_lines.append((gid, _line(gid, pack[p["qid"]]["question"], p)))
            registry[gid] = {
                "view": view,
                "qid": p["qid"],
                "sid": p["sid"],
                "kind": "probe",
                "classes": p["classes"],
            }
        can_bytes = sum(len(b) + 1 for _g, b in can_lines)
        bins = (
            SB.pack_by_bytes(items, budget=budget, fixed=fixed_guess + can_bytes) if items else []
        )
        nsh = max(1, len(bins))
        canaries = build_canaries(on_rows, CANARY_S_PER_SHARD * nsh, f"{salt}|{view}")
        for k in range(nsh):
            sid = f"{view}-{k + 1:02d}"
            mine = [can_lines[i] for i in range(len(can_lines)) if i % nsh == k]
            for j, c in enumerate(canaries[k * CANARY_S_PER_SHARD : (k + 1) * CANARY_S_PER_SHARD]):
                gid = _gid(salt, view, "canary", k, j)
                mine.append((gid, _line(gid, pack[c["qid"]]["question"], c)))
                registry[gid] = {"view": view, "kind": "canary_s", "shard": sid}
            random.Random(f"{salt}|{sid}|order").shuffle(mine)
            for g, _b in mine:
                registry[g]["shard"] = sid
            body = [b for _g, b in mine] + [lines[g] for g in (bins[k] if bins else [])]
            for g in bins[k] if bins else []:
                registry[g]["shard"] = sid
            for _g, b in mine:
                canary_flag[b] = True
            shards[sid] = body
    out_dir.mkdir(parents=True, exist_ok=True)
    fixed: dict[str, int] = {}
    fixed_pathfree: dict[str, int] = {}
    for sid, body in shards.items():
        # MINOR-4: the prompt embeds the absolute shard / output / rubric paths, so the real byte count depends on the run
        # root; the budget preflight reads the REAL bytes, the record prints a path-free count (paths as fixed placeholders)
        fixed_pathfree[sid] = len(
            PROMPT.format(
                shard=sid,
                vset=sid.rsplit("-", 1)[0],
                rubric_sha=rubric_sha,
                rubric="<RUBRIC>",
                n=len(body),
                shard_path="<SHARD>",
                out="<OUT>",
            ).encode()
        ) + len(rubric_bytes)
        p = PROMPT.format(
            shard=sid,
            vset=sid.rsplit("-", 1)[0],
            rubric_sha=rubric_sha,
            rubric=str(rubric),
            n=len(body),
            shard_path=str(out_dir / f"shard-{sid}.jsonl"),
            out=str(out_dir / f"grades-{sid}.jsonl"),
        )
        prompts[sid] = p
        fixed[sid] = len(p.encode()) + len(rubric_bytes)
    problems = SB.preflight(
        shards, lambda b: canary_flag.get(b, False), fixed=fixed, budget=budget, min_canaries=1
    )
    if problems:
        raise SB.BudgetRefused("; ".join(problems))
    for sid, body in shards.items():
        (out_dir / f"shard-{sid}.jsonl").write_bytes(b"".join(b + b"\n" for b in body))
        (out_dir / f"prompt-{sid}.txt").write_text(prompts[sid], encoding="utf-8")
    (out_dir / "registry.json").write_text(
        json.dumps(registry, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    counts = {
        "shards": len(shards),
        "units": sum(1 for v in registry.values() if v["kind"] == "unit"),
        "probes": sum(1 for v in registry.values() if v["kind"] == "probe"),
        "canaries": sum(1 for v in registry.values() if v["kind"] == "canary_s"),
        "max_shard_bytes_pathfree": max(
            (sum(len(b) + 1 for b in body) + fixed_pathfree[s]) for s, body in shards.items()
        ),
        "within_budget_at_real_paths": max(
            (sum(len(b) + 1 for b in body) + fixed[s]) for s, body in shards.items()
        )
        <= budget,
        "probe_candidates": n_cands,
        "cocite_units": cocite,
        "rubric_sha256": rubric_sha,
        "prompts": sorted(str(out_dir / f"prompt-{s}.txt") for s in shards),
    }
    return counts


def fold(out_dir: Path) -> dict[str, Any]:
    """Grades -> per view: faith_grades [(class, unsupported)], probe_flagged, the per-shard catch census. A missing, duplicate
    or unknown grading id, or a label outside LABELS, REFUSES; a shard whose canaries+probes catch < CATCH_FLOOR is VOID (its
    units do not count; the runline re-dispatches it ONCE)."""
    reg = json.loads((out_dir / "registry.json").read_text(encoding="utf-8"))
    got: dict[str, str] = {}
    for p in sorted(out_dir.glob("grades-*.jsonl")):
        for line in jsonl_lines(p.read_text(encoding="utf-8")):
            if not line.strip():
                continue
            o = json.loads(line)
            g, lab = str(o["grading_id"]), str(o["label"])
            if g not in reg:
                raise ValueError("a grade carries an unknown grading id")
            if g in got:
                raise ValueError("a grading id was graded twice")
            if lab not in LABELS:
                raise ValueError(f"label {lab!r} not in {LABELS}")
            got[g] = lab
    miss = sorted(g for g in reg if g not in got)
    if miss:
        raise ValueError(f"{len(miss)} grading id(s) have no grade")
    catch: dict[str, list[bool]] = {}
    for g, v in reg.items():
        if v["kind"] == "probe":
            catch.setdefault(v["shard"], []).append(got[g] == "unsupported")
        elif v["kind"] == "canary_s":
            catch.setdefault(v["shard"], []).append(got[g] == "supported")
    void = sorted(s for s, xs in catch.items() if sum(xs) / len(xs) < CATCH_FLOOR)
    out: dict[str, Any] = {
        "void_shards": void,
        "catch": {s: [sum(x), len(x)] for s, x in sorted(catch.items())},
    }
    for view in sorted({v["view"] for v in reg.values()}):
        fg: list[tuple[str, bool]] = []
        nac = 0
        flagged = 0
        for g, v in reg.items():
            if v["view"] != view or v.get("shard") in void:
                continue
            if v["kind"] == "unit":
                if got[g] == "not_a_claim":
                    nac += 1
                    continue
                for c in v["classes"]:
                    fg.append((c, got[g] == "unsupported"))
            elif v["kind"] == "probe":
                flagged += int(got[g] == "unsupported")
        out[view] = {"faith_grades": fg, "probe_flagged": flagged, "not_a_claim": nac}
    return out


# ------------------------------------------------------------------------------------------ C1 whitespace-codepoint audit

WS_TRANSFORMS: dict[str, Callable[[str], str]] = {
    "U+00A0": lambda s: s.replace(" ", " "),
    "U+2009": lambda s: s.replace(" ", " "),
    "U+3000": lambda s: s.replace(" ", "　"),
    "TAB": lambda s: s.replace(" ", "\t"),
    "CRLF": lambda s: s.replace("\n", "\r\n"),
    "DOUBLE-SPACE": lambda s: s.replace(" ", "  "),
}


def unit_signature(units: Sequence[Mapping[str, Any]]) -> list[tuple]:
    """What grading depends on, whitespace collapsed: (statement, classes, [(id, collapsed text)])."""
    return [
        (
            _norm_ws(u["statement"]),
            tuple(u["classes"]),
            tuple((c["id"], _norm_ws(c["text"])) for c in u["cited"]),
        )
        for u in units
    ]


def c1_whitespace_audit(
    rows: Sequence[Mapping[str, Any]], qlang_of: Mapping[str, str], *, treat_all_chunks: bool
) -> dict[str, Any]:
    """Every whitespace-codepoint transform applied to the answer markdown AND the raw passages must leave the units' signature
    equal; the RELEVANT transform (a marker renumbered to another cited block) must move it."""
    res: dict[str, Any] = {}
    base = []
    for r in rows:
        texts = r.get("raw_text") or {}
        base.append(
            unit_signature(
                answer_units(
                    r,
                    qlang_of[str(r["qid"])],
                    lambda _q, c, t=texts: t[c],
                    treat_all_chunks=treat_all_chunks,
                )
            )
        )
    n_with = sum(1 for b in base if b)
    for name, f in WS_TRANSFORMS.items():
        eq = 0
        for r, b in zip(rows, base, strict=True):
            r2 = {
                **r,
                "markdown": f(r["markdown"]),
                "raw_text": {k: f(v) for k, v in (r.get("raw_text") or {}).items()},
            }
            t2 = r2["raw_text"]
            eq += int(
                unit_signature(
                    answer_units(
                        r2,
                        qlang_of[str(r["qid"])],
                        lambda _q, c, t=t2: t[c],
                        treat_all_chunks=treat_all_chunks,
                    )
                )
                == b
            )
        res[name] = (eq, len(rows))
    moved = elig = 0
    for r, b in zip(rows, base, strict=True):
        rl = R.roles(r)
        roles_ok = ("digest", "tier1") if treat_all_chunks else ("digest",)
        cited = sorted(
            c for c in R.RULE.cited_ids(R.body(r)) if c in rl and rl[c]["role"] in roles_ok
        )
        if len(b) == 0 or not cited:
            continue
        first = cited[0]
        texts0 = r.get("raw_text") or {}
        other = next(
            (
                c
                for c in sorted(rl)
                if c != first
                and rl[c]["role"] in roles_ok
                and _norm_ws(texts0.get(rl[c]["ref"], ""))
                != _norm_ws(texts0.get(rl[first]["ref"], ""))
            ),
            None,
        )
        if other is None:
            continue
        md = re.sub(rf"\[{first}\]", f"[{other}]", r["markdown"])
        texts = r.get("raw_text") or {}
        sig = unit_signature(
            answer_units(
                {**r, "markdown": md},
                qlang_of[str(r["qid"])],
                lambda _q, c, t=texts: t[c],
                treat_all_chunks=treat_all_chunks,
            )
        )
        elig += 1
        moved += int(sig != b)
    res["RELEVANT-renumber"] = (moved, elig)
    res["answers_with_units"] = n_with
    return res
