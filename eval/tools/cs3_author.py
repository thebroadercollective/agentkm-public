"""Codesplit Row 3-4a (session 130, lane CSAUTHOR): the AUTHORING KIT of the 630-question pack — the seeded SEED DRAW, the
shard / mint / admit / post-check plumbing of the Fable 5.1 authoring sitting, the MODEL-FREE checks on the agents' outputs
and the MERGE into item_audit_row3's schema of record (+ ``needs``, ``doc`` per judgment, queries.jsonl, families.jsonl).
Governing card: eval/reports/session-130/card3/PLAN-r6.txt Row 3-4a/4b/4c (owner R-130-8, R-130-13 option B, R-130-17 cap 24). The precedent
is OI-341x's two-step authoring (eval/tools/oi341x_draw.py, oi341x_authoring.py; dispatch texts
eval/reports/session-111/lanes/pk/dispatch/D-NEED.txt, D-QUESTION-<L>.txt); this kit adds a third, VERIFY step (the gold
grade). This module calls NO model: the agents are dispatched by the CONTROLLER (texts under
eval/reports/session-130/csauthor/dispatch/). Every text-bearing file lives under a ``local-only/`` directory; every report
is COUNTS ONLY (no question text, no quote, no id).

THE THREE STEPS (a "judgement" = ONE input record dispatched to ONE authoring agent — booked at ADMIT, before dispatch):
  need     one record per NEED UNIT (a code window of one fence of one document; seed text + read-only prose context): an
           English subject gloss + property asked (no 4-word run copied from the seed), an answer type, and ``answer_quote``
           = an EXACT, UNIQUE substring of the seed window (the gold code span) — or a refusal with a reason.
  question one record per QUESTION (a role of a selected unit): the question in its language from the gloss fields ONLY
           (never the seed), in the role's INTENT: ``prose`` (a prose-intent question: no code identifier of the seed, no
           code punctuation, no backticks) or ``code``.
  verify   one record per QUESTION: an independent agent grades 0..3 whether the gold quote answers the question (it sees
           the question, the quote and the seed window; never the gloss). The grade becomes the gold judgment's grade; a
           grade < 2 drops the UNIT (both its questions) and a spare takes its roles.
UNITS AND ROLES. A zh / es / ru unit carries TWO questions on ONE need (en->L in P1 and L->L in P2: one translation family);
an en unit carries en->en and, for 90 of the 180 primary en units, a second X->en question (zh / es / ru -> en, P3, 30
each). 630 questions = 180 en + 60 x 3 L units. Per-work cap CAP (24, R-130-17) counts QUESTIONS (item_audit I4). Q-prose: a third of every
pair stratum's slots (rounded up) are prose-intent, so every class sits >= 0.33 > 0.25 (I4); a replaced unit's slots keep
their intent. The KW0-movable quota (I5 >= 144) and the movable share (I6 >= 0.50) are steered by the draw's TIERS:
  T1 movable-eligible + clean: the window lies inside a LARGE fence (lists ``big``) of an affected, passing document and no
     distinctive line (>= 30 stripped chars) of it occurs anywhere outside an affected large fence (KW0 removes every copy);
  T2 movable-eligible, exposed (a copy exists outside — KW0 may not make it unreachable; merge's recomputation decides);
  T3 anchored in an affected document, not movable (a small fence);  T4 any other code-bearing document.
GOLD over the TRANSLATION FAMILY (merge): the anchor occurrence of the quote plus every other VERBATIM occurrence of it in
the corpus whose overlapping retrievable chunks are all labelled the unit's evidence language (same-language copies; grade
= the verify grade, ``source`` "copy"). Cross-language verbatim copies are NOT gold (the class key 4b reads every gold code
chunk's stored language; a cross-language copy would move the class) — they are counted, and they JOIN FAMILIES: units
whose gold or copy spans overlap are one family (union-find), so family_collapsed collapses aligned copies only (D-IMPL-322).
The class column is computed by cs3_arms.class_keys on the AA store (the function runline 06 re-runs, I3b) and
``kw0_movable`` by item_audit_row3.movable_recomputed (I5) — the pack meets I3b / I5 by construction and 06 re-checks both.

Subcommands (exit 0 ok | 3 refused | 4 merge incomplete):
  draw     READ ONLY on the clone (one REPEATABLE READ READ ONLY transaction, statement_timeout 30 s, current_database()
           asserted; documents by doc_id keyset pages, chunks by doc_id): candidates -> tiers -> the seeded ranked order
           (primaries + 25 % spares per language) -> local-only units.jsonl + the planned selection; --report counts.
  select   (re)computes the SELECTION from the accepted / failed state (incremental: a kept unit keeps its roles).
  shards   the step's input shards for the wave (need: every unit lacking an accepted need; question: every selected
           role lacking an accepted question (at most MAX_QUESTION_ATTEMPTS per role); verify: every accepted question
           lacking a grade), dealt into <= 6 lanes.
  mint     one FRESH scratch dir per lane (O_EXCL render + marker) + the wave registry (lane -> render, output path).
  admit    the METER: books one judgement per dispatched record BEFORE dispatch; REFUSES when 4a's total would pass the
           4a stop (1.25 x 1,890 = 2,362) or the meter total would pass OPTION_B_HARD_STOP 18,125 (cs3_labels).
  snapshot / postcheck   the confinement post-check of a wave (F-s130-7 choice: the RUN ROOT and the SCRATCH ROOT are
           GATING — the only change is every declared output appearing; the main checkout's git-status / tracked-mtime
           drift is REPORT-ONLY, because the controller may act there between waves, and a CONTENT scan of every changed
           or untracked main-checkout file for this run's minted ids is GATING — an agent writing into the tree is caught by
           what it wrote, not by who else touched the tree).
  check    the model-free checks of a wave's outputs (one record per input, closed schema, enums, verbatim + unique quote
           inside the seed window, quote size, the copied-run rule, question length, the prose-intent rule, grade enum);
           accepted records -> local-only/accepted/<step>.jsonl, failures -> the state; --report counts.
  extend   the NEXT n seeded spares of one language, only in works with room under the current selection (a short
           stratum whose usable spares are all cap-blocked); recorded in draw-meta; the next need wave writes their needs.
  drop     controller-named selected units -> dropped (their roles go to spares at the next select): the recovery when the
           merge's strata are full but I5 / I6 fail (the merge then writes local-only/state/drop-suggest.json).
  merge    the pack (item_audit_row3 schema + needs + doc), queries.jsonl, families.jsonl — joined on MINTED ids, never on
           text (OI-487) — + item_audit_row3.pack_checks; exit 4 (nothing written to --out-dir) while a stratum is short.
  tally    the 4a judgements booked on the meter.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import secrets
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws_quote_locate import count_quote, locate_quote  # noqa: E402  (R-136-37 rule; lane FOLLOWUPS)

#: the plan's strata (item_audit_row3.NEED, imported at use so this table and the gate cannot drift — pinned by a test)
L_LANGS = ("zh", "es", "ru")
EV_LANGS = ("en", *L_LANGS)
EN_UNITS, L_UNITS, P3_PER_LANG = 180, 60, 30
SPARE_SHARE = 0.25
#: owner R-130-17 ("Raise the cap to 24"): equal to item_audit_row3.CAP (pinned by test); F-CSAUTHOR-1 / probes/p01_frontier.out
CAP = 24
PROSE_SHARE = 1 / 3
LANES_MAX = 6
#: PLAN-r5 section 5: authoring ~3 judgements per question = ~1,890 (told); this kit's 4a stop = 1.25 x that (the plan's rule)
TOLD_4A = 1890
STOP_4A = 2362
MAX_QUESTION_ATTEMPTS = 2
WINDOW_MAX = 2400
WINDOW_MIN_CHARS, WINDOW_MIN_LINES = 80, 3
DISTINCT_LINE = 30
QUOTE_CHARS = (30, 1500)
QUOTE_MAX_LINES = 30
CONTEXT_CHARS = 600
DEDUPE_SHARE = 0.5
MAX_COPIED_RUN = 4
GLOSS_MAX_WORDS = 12
ANSWER_TYPES = ("procedure", "definition", "name", "quantity", "yes_no", "behaviour")
REFUSAL_REASONS = ("boilerplate", "fragment", "unreadable", "no_answerable_code", "other")
INTENTS = ("prose", "code")
VERIFY_REASONS = ("answers", "partial", "related_only", "unrelated", "question_unclear")
STEPS = ("need", "question", "verify")
MINTED = re.compile(rb"cs3[nq]-[0-9a-f]{12}")
NEED_FIELDS = ("need_id", "subject_gloss", "property_asked", "answer_type", "answer_quote")
QUESTION_FIELDS = ("qid", "query", "language")
VERIFY_FIELDS = ("qid", "grade", "reason")
METER_STEP = "4a authoring"
_WORD = re.compile(r"\w+")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CODE_PUNCT = ("`", "()", "::", "->", "=>", "{", "}", ";", "==", "[]", "</", "/>")


class AuthorRefused(RuntimeError):
    """A pre-condition of the kit does not hold; nothing was written."""


# ---------------------------------------------------------------------------------------------------------------------
# small io
# ---------------------------------------------------------------------------------------------------------------------


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_file(p: Path) -> str:
    return sha_bytes(Path(p).read_bytes())


def read_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def write_jsonl(p: Path, rows: Iterable[Mapping[str, Any]]) -> str:
    data = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(data, encoding="utf-8")
    return sha_bytes(data.encode("utf-8"))


def write_json(p: Path, body: Any) -> None:
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(
        json.dumps(body, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def require_local(p: Path) -> None:
    if "local-only" not in Path(p).parts:
        raise AuthorRefused(f"{p}: text- or id-bearing files live under a local-only/ directory")


def h(seed: int, *parts: object) -> str:
    return sha_bytes("|".join([str(seed), *map(str, parts)]).encode("utf-8"))


def need_id(seed: int, doc_id: str, start: int) -> str:
    return "cs3n-" + h(seed, "need", doc_id, start)[:12]


def qid_of(nid: str, pair: str) -> str:
    return "cs3q-" + sha_bytes(f"{nid}|{pair}".encode())[:12]


def work(
    p: str,
) -> str:  # P12's work key, verbatim (eval/reports/session-130/card3/probes/c2_corpus_r5.py `work`)
    b = os.path.splitext(os.path.basename(p))[0].lower()
    return re.sub(r"(^|[-_])(en|ru|zh|es|de|fr|it|pt|tr)(?=$|[-_])", "", b).strip("-_")


def distinct_lines(txt: str) -> list[str]:
    return [s for s in (ln.strip() for ln in txt.split("\n")) if len(s) >= DISTINCT_LINE]


def pair_class(pair: str) -> str:
    """R-114-5/6/8/9 over the pair label (the class the 4b key reproduces when the gold's chunk language = the pair's)."""
    q, _, ev = pair.partition("-")
    if q == "en":
        return "P1" if ev in EV_LANGS else "P2"
    return "P3" if ev == "en" else "P2"


# ---------------------------------------------------------------------------------------------------------------------
# DRAW (pure core: candidates are built by the IO layer; tiers, ranking and the planned selection are pure)
# ---------------------------------------------------------------------------------------------------------------------


def window_of(
    body_start: int, body_end: int, canon: str, seed: int, key: str
) -> tuple[int, int] | None:
    """The seed window inside a fence body: the whole body when <= WINDOW_MAX chars, else a seeded LINE-ALIGNED window
    of <= WINDOW_MAX chars. None when the body is too thin (< WINDOW_MIN_CHARS or < WINDOW_MIN_LINES non-empty lines)."""
    body = canon[body_start:body_end]
    if (
        len(body.strip()) < WINDOW_MIN_CHARS
        or sum(1 for ln in body.split("\n") if ln.strip()) < WINDOW_MIN_LINES
    ):
        return None
    if len(body) <= WINDOW_MAX:
        return body_start, body_end
    starts = [body_start] + [body_start + i + 1 for i, ch in enumerate(body) if ch == "\n"]
    starts = [s for s in starts if s + WINDOW_MAX <= body_end] or [body_start]
    s = starts[int(h(seed, "window", key), 16) % len(starts)]
    e = min(body_end, s + WINDOW_MAX)
    nl = canon.rfind("\n", s, e)
    e = nl if nl > s + WINDOW_MIN_CHARS else e
    return s, e


def tier_of(cand: Mapping[str, Any]) -> int:
    if cand["movable_eligible"]:
        return 1 if cand["clean"] else 2
    return 3 if cand["affected"] else 4


def rank_candidates(
    cands: Sequence[Mapping[str, Any]], seed: int, dedupe_scope: str = "language"
) -> list[dict[str, Any]]:
    """Tier first, then a seeded hash; near-duplicates (>= DEDUPE_SHARE of a candidate's distinctive lines already taken
    by a higher-ranked candidate) are dropped. ``dedupe_scope`` "language" (default): within one evidence language — the
    en and the zh copy of one listing stay TWO units (they measure different strata: en->en vs en->zh / zh->zh) and merge
    puts them in ONE translation family (their verbatim copies overlap); "all": across languages too (one unit)."""
    if dedupe_scope not in ("language", "all"):
        raise AuthorRefused(f"dedupe_scope {dedupe_scope!r}")
    order = sorted(cands, key=lambda c: (tier_of(c), h(seed, "rank", c["doc_id"], c["win_start"])))
    seen: dict[str, set[str]] = defaultdict(set)
    out: list[dict[str, Any]] = []
    for c in order:
        key = str(c["lang"]) if dedupe_scope == "language" else "*"
        lines = set(c["lines"])
        if lines and len(lines & seen[key]) >= DEDUPE_SHARE * len(lines):
            continue
        seen[key] |= lines
        out.append(dict(c, tier=tier_of(c)))
    return out


def slot_intents(pair: str, k: int, seed: int) -> list[str]:
    """A third of the pair stratum's k slots (rounded up) are prose-intent, chosen by a seeded hash — fixed at the draw,
    inherited by a replacement."""
    ranked = sorted(range(k), key=lambda i: h(seed, "intent", pair, i))
    prose = set(ranked[: -(-k // 3)])
    return ["prose" if i in prose else "code" for i in range(k)]


def strata_slots(seed: int) -> dict[str, list[str]]:
    import item_audit_row3 as IA

    return {pair: slot_intents(pair, k, seed) for pair, k in IA.NEED.items()}


def plan_selection(
    ranked: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    seed: int,
    keep: Mapping[str, Mapping[str, Any]] | None = None,
    excluded: set[str] | frozenset[str] = frozenset(),
    cap: int = CAP,
    cap_scope: str = "work",
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """The selection: need_id -> {lang, work, roles: [{pair, slot, intent, qid}]}.

    ``ranked`` = per evidence language, the units in draw order (primaries first, then spares). ``keep`` = a previous
    selection: every kept unit not in ``excluded`` keeps its roles (stable — its questions may already exist); vacated slots
    are refilled from the remaining units in rank order, respecting the per-work cap over QUESTIONS. Round 1 (no keep):
    L units take their two roles; en units their en-en role; then the 90 P3 roles go to en units in REVERSE rank (the
    least-movable first, so the scarce affected works' slots carry P1 questions) where the work has room. Languages fill
    scarcest first (ru, es, zh, then en). ``cap`` / ``cap_scope`` default to item_audit_row3's I4 (CAP questions per WORK
    over the whole pack); ``cap_scope="work_lang"`` (CAP per work AND evidence language) exists for the feasibility probe
    only — a pack drawn under it FAILS I4 as the gate stands."""
    if cap_scope not in ("work", "work_lang"):
        raise AuthorRefused(f"cap_scope {cap_scope!r}")

    def ck(w: str, lang: str) -> str:
        return w if cap_scope == "work" else f"{w}|{lang}"

    slots = strata_slots(seed)
    keep = {k: v for k, v in (keep or {}).items() if k not in excluded}
    sel: dict[str, dict[str, Any]] = {k: json.loads(json.dumps(v)) for k, v in keep.items()}
    load: Counter[str] = Counter()
    taken: dict[str, set[int]] = defaultdict(set)
    for v in sel.values():
        load[ck(v["work"], v["lang"])] += len(v["roles"])
        for r in v["roles"]:
            taken[r["pair"]].add(int(r["slot"]))

    def free(pair: str) -> list[int]:
        return [i for i in range(len(slots[pair])) if i not in taken[pair]]

    def role(nid: str, pair: str, slot: int) -> dict[str, Any]:
        taken[pair].add(slot)
        return {"pair": pair, "slot": slot, "intent": slots[pair][slot], "qid": qid_of(nid, pair)}

    short: dict[str, int] = {}
    for lang in ("ru", "es", "zh", "en"):
        pairs = [f"en-{lang}"] + ([f"{lang}-{lang}"] if lang != "en" else [])
        need = len(free(pairs[0]))
        for u in ranked.get(lang, []):
            if need <= 0:
                break
            nid = u["need_id"]
            if nid in sel or nid in excluded:
                continue
            if load[ck(u["work"], lang)] + len(pairs) > cap:
                continue
            sel[nid] = {"lang": lang, "work": u["work"], "tier": u["tier"], "roles": []}
            for p in pairs:
                sel[nid]["roles"].append(role(nid, p, free(p)[0]))
            load[ck(u["work"], lang)] += len(pairs)
            need -= 1
        if need > 0:
            short[f"en-{lang}"] = need
    # the P3 roles (X -> en) ride on selected en units first (least-movable first; a unit carries at most one)
    en_units = [u for u in ranked.get("en", []) if u["need_id"] in sel]
    for lang in L_LANGS:
        pair = f"{lang}-en"
        for u in reversed(en_units):
            if not free(pair):
                break
            s = sel[u["need_id"]]
            # a ride-on joins ONLY a unit that carries exactly its en-en role (Fable csauthor-diag MAJOR-1: a role-COUNT guard
            # let a kept STANDALONE X-en unit take a second role of its own pair on a re-select — one qid twice)
            if [r["pair"] for r in s["roles"]] != ["en-en"] or load[ck(s["work"], "en")] + 1 > cap:
                continue
            s["roles"].append(role(u["need_id"], pair, free(pair)[0]))
            load[ck(s["work"], "en")] += 1
        # then STANDALONE en units carrying only the X -> en role (least-movable first), where the work has room
        for u in reversed(ranked.get("en", [])):
            if not free(pair):
                break
            nid = u["need_id"]
            if nid in sel or nid in excluded or load[ck(u["work"], "en")] + 1 > cap:
                continue
            sel[nid] = {
                "lang": "en",
                "work": u["work"],
                "tier": u["tier"],
                "roles": [role(nid, pair, free(pair)[0])],
            }
            load[ck(u["work"], "en")] += 1
        if free(pair):
            short[pair] = len(free(pair))
    stats = {
        "units": len(sel),
        "questions": sum(len(v["roles"]) for v in sel.values()),
        "short": short,
        "max_work_load": max(load.values()) if load else 0,
        "works": len(load),
    }
    return sel, stats


def planned_counts(sel: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Counts the selection would give IF every unit passes (report-only, the draw's planning line)."""
    by_pair: Counter[str] = Counter()
    prose: Counter[str] = Counter()
    n_cls: Counter[str] = Counter()
    mov_p1 = anchored = 0
    for v in sel.values():
        for r in v["roles"]:
            by_pair[r["pair"]] += 1
            c = pair_class(r["pair"])
            n_cls[c] += 1
            prose[c] += r["intent"] == "prose"
            anchored += v["tier"] <= 3
            mov_p1 += c == "P1" and v["tier"] == 1
    n = sum(by_pair.values())
    return {
        "questions": n,
        "by_pair": dict(sorted(by_pair.items())),
        "by_class": dict(sorted(n_cls.items())),
        "prose_share_by_class": {k: round(prose[k] / n_cls[k], 3) for k in sorted(n_cls)},
        "planned_p1_kw0_movable_T1": mov_p1,
        "planned_p1_T1_or_T2": sum(
            1
            for v in sel.values()
            for r in v["roles"]
            if pair_class(r["pair"]) == "P1" and v["tier"] <= 2
        ),
        "planned_movable_share": round(anchored / max(1, n), 3),
    }


# ---------------------------------------------------------------------------------------------------------------------
# CHECKS (model-free; OI-487-legal: every verbatim rule is against the SOURCE text)
# ---------------------------------------------------------------------------------------------------------------------


def copied_run(gloss: str, seed_text: str, n: int = MAX_COPIED_RUN) -> bool:
    g = _WORD.findall(gloss.casefold())
    s = _WORD.findall(seed_text.casefold())
    grams = {tuple(s[i : i + n]) for i in range(len(s) - n + 1)}
    return any(tuple(g[i : i + n]) in grams for i in range(len(g) - n + 1))


def exact_need_quote(rec: Mapping[str, Any], unit: Mapping[str, Any]) -> dict[str, Any]:
    """An ACCEPTED need with its ``answer_quote`` replaced by the EXACT seed-window slice the whitespace-tolerant locate
    found (R-136-37) — so build_items' ``.index``, the copy scan and the gold quote stay byte-exact. A refusal, or a quote
    that is already exact, is returned unchanged (a copy)."""
    out = dict(rec)
    if rec.get("refused") is True:
        return out
    text = str(unit["text"])
    loc = locate_quote(text, str(rec["answer_quote"]))
    if loc is not None and loc[2]:
        out["answer_quote"] = text[loc[0] : loc[1]]
    return out


def check_need(rec: Mapping[str, Any], unit: Mapping[str, Any]) -> list[str]:
    """Violations of one need record against its unit ([] = accepted; a clean refusal is accepted as a refusal)."""
    if rec.get("refused") is True:
        extra = set(rec) - {"need_id", "refused", "reason"}
        if extra:
            return ["refusal carries extra fields"]
        return [] if rec.get("reason") in REFUSAL_REASONS else ["refusal reason outside the enum"]
    if set(rec) != set(NEED_FIELDS):
        return ["fields != the closed need schema"]
    if any(not isinstance(rec[f], str) or not rec[f].strip() for f in NEED_FIELDS):
        return ["a need field is empty or not a string"]
    out: list[str] = []
    if rec["answer_type"] not in ANSWER_TYPES:
        out.append("answer_type outside the enum")
    text, q = str(unit["text"]), str(rec["answer_quote"])
    # R-136-37 / CLAUDE.md TEST CARD C1 (lane FOLLOWUPS, session 136): whitespace CODEPOINTS are irrelevant to the
    # verbatim check (exact first, then whitespace-run tolerant); the accepted record is rewritten to the EXACT window
    # slice by exact_need_quote. The rule string below is unchanged so violations_by_rule keys stay comparable.
    n = count_quote(text, q)
    if n == 0:
        out.append("answer_quote is not an exact substring of the seed window")
    elif n > 1:
        out.append("answer_quote occurs more than once in the seed window")
    # Fable r1 MAJOR-2: the bounds bind the author's spelling AND, for a uniquely located quote, the slice that
    # exact_need_quote STORES (a whitespace-tolerant locate can store more lines / characters than were typed).
    sizes = [q]
    if n == 1:
        loc = locate_quote(text, q)
        if loc is not None:
            sizes.append(text[loc[0] : loc[1]])
    if any(
        not (QUOTE_CHARS[0] <= len(x.strip()) and len(x) <= QUOTE_CHARS[1])
        or x.count("\n") + 1 > QUOTE_MAX_LINES
        for x in sizes
    ):
        out.append("answer_quote size outside the bounds")
    for f in ("subject_gloss", "property_asked"):
        if len(_WORD.findall(rec[f])) > GLOSS_MAX_WORDS:
            out.append(f"{f} longer than {GLOSS_MAX_WORDS} words")
        if copied_run(rec[f], text + "\n" + str(unit.get("context_before") or "")):
            out.append(f"{f} copies a {MAX_COPIED_RUN}-word run of the seed")
    return out


def code_identifiers(code: str) -> set[str]:
    """Identifier-like tokens of the seed's code: snake_case / camelCase / digit-bearing names, and any name called,
    namespaced or member-accessed (``name(``, ``name::``, ``.name``). Case-folded."""
    out: set[str] = set()
    for m in _IDENT.finditer(code):
        t = m.group(0)
        if len(t) < 3:
            continue
        nxt, prv = code[m.end() : m.end() + 2], code[max(0, m.start() - 2) : m.start()]
        if (
            "_" in t.strip("_")
            or re.search(r"[a-z][A-Z]", t)
            or re.search(r"\d", t)
            or nxt.startswith("(")
            or nxt == "::"
            or prv.endswith(".")
            or prv == "::"
        ):
            out.add(t.casefold())
    return out


def check_question(
    rec: Mapping[str, Any], role: Mapping[str, Any], unit: Mapping[str, Any]
) -> list[str]:
    from oi341x_authoring import question_length_ok

    if set(rec) != set(QUESTION_FIELDS):
        return ["fields != the closed question schema"]
    if not isinstance(rec["query"], str) or not rec["query"].strip():
        return ["empty query"]
    lang = role["pair"].partition("-")[0]
    out: list[str] = []
    if rec["language"] != lang:
        out.append("language != the role's question language")
    q = rec["query"]
    if not question_length_ok(q, lang):
        out.append("question length outside the rule")
    if role["intent"] == "prose":
        words = {w.casefold() for w in _IDENT.findall(q)}
        if words & code_identifiers(str(unit["text"])):
            out.append("prose-intent question names a code identifier of the seed")
        if any(p in q for p in _CODE_PUNCT):
            out.append("prose-intent question carries code punctuation")
    return out


def check_verify(rec: Mapping[str, Any]) -> list[str]:
    if set(rec) != set(VERIFY_FIELDS):
        return ["fields != the closed verify schema"]
    g = rec["grade"]
    if isinstance(g, bool) or not isinstance(g, int) or g not in (0, 1, 2, 3):
        return ["grade outside 0..3"]
    return [] if rec["reason"] in VERIFY_REASONS else ["reason outside the enum"]


# ---------------------------------------------------------------------------------------------------------------------
# STATE (a run root: <run>/local-only/{draw,state,accepted,shards,out}/; registries + admissions + reports at <run>/)
# ---------------------------------------------------------------------------------------------------------------------


class Run:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.lo = self.root / "local-only"

    @property
    def units_path(self) -> Path:
        return self.lo / "draw" / "units.jsonl"

    def units(self) -> dict[str, dict[str, Any]]:
        return {str(u["need_id"]): u for u in read_jsonl(self.units_path)}

    def draw_meta(self) -> dict[str, Any]:
        return json.loads((self.lo / "draw" / "draw-meta.json").read_text(encoding="utf-8"))

    def accepted(self, step: str) -> list[dict[str, Any]]:
        p = self.lo / "accepted" / f"{step}.jsonl"
        return read_jsonl(p) if p.is_file() else []

    def state(self) -> dict[str, Any]:
        p = self.lo / "state" / "state.json"
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
        return {"selection": {}, "dropped_units": [], "question_attempts": {}, "failed_needs": []}

    def save_state(self, st: Mapping[str, Any]) -> None:
        write_json(self.lo / "state" / "state.json", st)

    def ranked(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for u in read_jsonl(self.units_path):
            out[str(u["lang"])].append(u)
        for v in out.values():
            v.sort(key=lambda u: int(u["rank"]))
        return out


def do_select(run: Run) -> dict[str, Any]:
    """Selection over units with an ACCEPTED (non-refused) need record, excluding dropped units."""
    st = run.state()
    meta = run.draw_meta()
    ok_needs = {str(r["need_id"]) for r in run.accepted("need") if not r.get("refused")}
    dropped = set(st["dropped_units"]) | set(st.get("failed_needs", []))
    ranked = {k: [u for u in v if u["need_id"] in ok_needs] for k, v in run.ranked().items()}
    sel, stats = plan_selection(
        ranked,
        seed=int(meta["seed"]),
        keep=st["selection"],
        excluded=dropped,
        cap=int(meta.get("cap", CAP)),
        cap_scope=str(meta.get("cap_scope", "work")),
    )
    st["selection"] = sel
    run.save_state(st)
    return {"selection": stats, "planned": planned_counts(sel)}


def _roles(st: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """qid -> role + need_id + unit lang, over the current selection."""
    return {
        r["qid"]: dict(r, need_id=nid, lang=v["lang"])
        for nid, v in st["selection"].items()
        for r in v["roles"]
    }


def step_inputs(run: Run, step: str) -> list[dict[str, Any]]:
    """The records a wave of ``step`` dispatches (the agent-visible fields only)."""
    units = run.units()
    st = run.state()
    if step == "need":
        done = {str(r["need_id"]) for r in run.accepted("need")} | set(st.get("failed_needs", []))
        return [
            {
                "need_id": u["need_id"],
                "language": u["lang"],
                "context_before": u["context_before"],
                "text": u["text"],
            }
            for u in sorted(units.values(), key=lambda u: int(u["rank"]))
            if u["need_id"] not in done
        ]
    needs = {str(r["need_id"]): r for r in run.accepted("need") if not r.get("refused")}
    roles = _roles(st)
    have_q = {str(r["qid"]) for r in run.accepted("question")}
    if step == "question":
        out = []
        for qid, r in sorted(roles.items()):
            if qid in have_q or int(st["question_attempts"].get(qid, 0)) >= MAX_QUESTION_ATTEMPTS:
                continue
            n = needs[r["need_id"]]
            out.append(
                {
                    "qid": qid,
                    "language": r["pair"].partition("-")[0],
                    "intent": r["intent"],
                    "subject_gloss": n["subject_gloss"],
                    "property_asked": n["property_asked"],
                    "answer_type": n["answer_type"],
                }
            )
        return out
    if step == "verify":
        have_v = {str(r["qid"]) for r in run.accepted("verify")}
        qs = {str(r["qid"]): r for r in run.accepted("question")}
        out = []
        for qid, r in sorted(roles.items()):
            if qid not in qs or qid in have_v:
                continue
            u, n = units[r["need_id"]], needs[r["need_id"]]
            out.append(
                {
                    "qid": qid,
                    "query": qs[qid]["query"],
                    "query_language": qs[qid]["language"],
                    "answer_quote": n["answer_quote"],
                    "text": u["text"],
                }
            )
        return out
    raise AuthorRefused(f"unknown step {step!r}")


def deal(
    records: Sequence[Mapping[str, Any]], step: str, lanes: int
) -> list[list[Mapping[str, Any]]]:
    """Round-robin into <= LANES_MAX lanes; question shards keep ONE language per lane (a lane writes one language)."""
    lanes = max(1, min(LANES_MAX, int(lanes)))
    if step != "question":
        return [list(records[i::lanes]) for i in range(lanes) if records[i::lanes]]
    by_lang: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in records:
        by_lang[str(r["language"])].append(r)
    langs = sorted(by_lang, key=lambda k: (-len(by_lang[k]), k))
    if len(langs) > lanes:
        raise AuthorRefused(
            f"{len(langs)} question languages need >= {len(langs)} lanes; got {lanes}"
        )
    share = {k: 1 for k in langs}
    for _ in range(
        lanes - len(langs)
    ):  # the spare lanes go to the language with the most records per lane
        k = max(langs, key=lambda x: (len(by_lang[x]) / share[x], x))
        share[k] += 1
    out: list[list[Mapping[str, Any]]] = []
    for k in langs:
        rs = by_lang[k]
        out += [rs[i :: share[k]] for i in range(share[k]) if rs[i :: share[k]]]
    return out


def wave_dir(run: Run, step: str, wave: str) -> Path:
    if not re.fullmatch(r"w[0-9]{1,2}", wave):
        raise AuthorRefused("a wave is named w<N>")
    return run.lo / "shards" / f"{step}-{wave}"


def do_shards(run: Run, step: str, wave: str, lanes: int) -> dict[str, Any]:
    d = wave_dir(run, step, wave)
    if d.exists():
        raise AuthorRefused(f"{d} exists: a wave's shards are cut ONCE")
    recs = step_inputs(run, step)
    if not recs:
        raise AuthorRefused(f"step {step}: nothing to dispatch")
    parts = deal(recs, step, lanes)
    shas = {}
    for i, part in enumerate(parts, start=1):
        p = d / f"lane{i:02d}.jsonl"
        shas[p.name] = write_jsonl(p, part)
    if step == "question":
        st = run.state()
        for r in recs:
            st["question_attempts"][r["qid"]] = int(st["question_attempts"].get(r["qid"], 0)) + 1
        run.save_state(st)
    return {
        "step": step,
        "wave": wave,
        "records": len(recs),
        "lanes": len(parts),
        "shard_sha256": shas,
    }


def render(rows: Sequence[Mapping[str, Any]]) -> str:
    out = []
    for i, r in enumerate(rows, start=1):
        out.append(f"===== record {i} / {len(rows)} =====")
        for k, v in r.items():
            out.append(f"--- {k} ---")
            out.append(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    return "\n".join(out) + "\n"


def _excl(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def do_mint(run: Run, step: str, wave: str, scratch_root: Path) -> dict[str, Any]:
    """One FRESH dir per lane under the scratch root (outside the run root and outside any git checkout): the lane's
    render (O_EXCL) and a marker. The output path is a NEW file under <run>/local-only/out/<step>-<wave>/ that must not
    exist. The registry is written ONCE."""
    d = wave_dir(run, step, wave)
    reg_path = run.root / f"registry-{step}-{wave}.json"
    if reg_path.exists():
        raise AuthorRefused(f"{reg_path} exists: a wave is minted ONCE")
    scratch_root = Path(scratch_root).resolve()
    if not scratch_root.is_dir():
        raise AuthorRefused(f"scratch root {scratch_root} is not a directory")
    if run.root.resolve() in [scratch_root, *scratch_root.parents]:
        raise AuthorRefused("the scratch root may not sit inside the run root")
    lanes = {}
    for shard in sorted(d.glob("lane*.jsonl")):
        lane = shard.stem.removeprefix("lane")
        ld = scratch_root / f"{step}-{wave}-lane{lane}-{secrets.token_hex(8)}"
        os.mkdir(ld, 0o700)
        rendered = render(read_jsonl(shard)).encode("utf-8")
        rp = ld / f"render-{step}-{wave}-lane{lane}.txt"
        _excl(rp, rendered)
        out = run.lo / "out" / f"{step}-{wave}" / f"lane{lane}.jsonl"
        if out.exists():
            raise AuthorRefused(f"{out} exists before the wave")
        _excl(
            ld / ".lane.json",
            json.dumps(
                {"step": step, "wave": wave, "lane": lane, "shard_sha256": sha_file(shard)}
            ).encode(),
        )
        lanes[lane] = {
            "shard": str(shard),
            "shard_sha256": sha_file(shard),
            "records": len(read_jsonl(shard)),
            "render": str(rp),
            "render_sha256": sha_bytes(rendered),
            "output": str(out),
        }
    if not lanes:
        raise AuthorRefused(f"no shards under {d}")
    (run.lo / "out" / f"{step}-{wave}").mkdir(parents=True, exist_ok=True)
    reg = {"step": step, "wave": wave, "scratch_root": str(scratch_root), "lanes": lanes}
    _excl(reg_path, (json.dumps(reg, indent=1, sort_keys=True) + "\n").encode())
    return reg


def registry(run: Run, step: str, wave: str) -> dict[str, Any]:
    p = run.root / f"registry-{step}-{wave}.json"
    if not p.is_file():
        raise AuthorRefused(f"no registry {p}: mint the wave first")
    return json.loads(p.read_text(encoding="utf-8"))


LANG_FILL = {
    "en": ("English", "4-15 words"),
    "es": ("Spanish", "4-15 words"),
    "ru": ("Russian", "4-15 words"),
    "zh": ("Chinese", "6-30 Chinese characters (spaces not counted)"),
}
TEXT_OPEN, TEXT_CLOSE = "----- dispatch text", "----- end -----"


def fill_dispatch(run: Run, step: str, wave: str, text_path: Path, out_dir: Path) -> dict[str, Any]:
    """One filled dispatch text per lane of a minted wave: the VERBATIM block of the committed D-*-CS3.txt with <RENDER>,
    <OUTPUT>, <N> (and, for a question lane, <LANGUAGE> / <LANGUAGE NAME> / <LENGTH RULE> from the lane's records) filled.
    Paths and counts only — the texts carry no corpus text, so they may sit beside the registry."""
    reg = registry(run, step, wave)
    body = Path(text_path).read_text(encoding="utf-8")
    if TEXT_OPEN not in body or TEXT_CLOSE not in body:
        raise AuthorRefused(f"{text_path}: no verbatim dispatch block")
    block = body.split(TEXT_OPEN, 1)[1].split("\n", 1)[1].split(TEXT_CLOSE, 1)[0]
    if f'step "{step}"' not in block:
        raise AuthorRefused(f"{text_path} is not the {step} step's text")
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    out = {}
    for lane, rec in sorted(reg["lanes"].items()):
        t = (
            block.replace("<RENDER>", rec["render"])
            .replace("<OUTPUT>", rec["output"])
            .replace("<N>", str(rec["records"]))
        )
        if step == "question":
            langs = {str(r["language"]) for r in read_jsonl(Path(rec["shard"]))}
            if len(langs) != 1:
                raise AuthorRefused(f"question lane {lane} holds {len(langs)} languages")
            lang = langs.pop()
            name, rule = LANG_FILL[lang]
            t = (
                t.replace("<LANGUAGE NAME>", name)
                .replace("<LENGTH RULE>", rule)
                .replace("<LANGUAGE>", lang)
            )
        if re.search(r"<[A-Z][A-Z ]+>", t):
            raise AuthorRefused(f"lane {lane}: an unfilled <FIELD> remains")
        p = Path(out_dir) / f"dispatch-{step}-{wave}-lane{lane}.txt"
        p.write_text(t.strip() + "\n", encoding="utf-8")
        out[lane] = {"text": str(p), "records": rec["records"]}
    return {"step": step, "wave": wave, "lanes": len(out), "texts": out}


AGENT_NAME, AGENT_MODEL = "cs3-author", "claude-fable-5-1"
AGENT_TEMPLATE = (
    Path(__file__).resolve().parents[1] / "packs" / "cs3author" / "cs3-author.agent-template.md"
)


def agent_definition_problems(installed: Path, template: Path = AGENT_TEMPLATE) -> list[str]:
    """The installed (untracked) agent definition is byte-equal to the committed template and pins: exactly name /
    description / tools / model; tools Read + Write; model claude-fable-5-1 (the owner's Fable floor); explicit-only."""
    from oi608 import rater_postcheck as RP

    if not Path(installed).is_file():
        return ["not installed"]
    text = Path(installed).read_text(encoding="utf-8")
    try:
        fm = RP.frontmatter(text)
    except ValueError as exc:
        return [str(exc)]
    out = []
    if set(fm) != {"name", "description", "tools", "model"}:
        out.append("frontmatter keys != name / description / tools / model")
    if fm.get("name") != AGENT_NAME:
        out.append(f"name is not {AGENT_NAME}")
    if {t.strip() for t in fm.get("tools", "").split(",") if t.strip()} != {"Read", "Write"}:
        out.append("tools != Read, Write")
    if fm.get("model") != AGENT_MODEL:
        out.append(f"model is not {AGENT_MODEL}")
    desc = fm.get("description", "").lower()
    if (
        "only" not in desc
        or "explicit" not in desc
        or any(x in desc for x in ("proactive", "whenever", "automatically"))
    ):
        out.append("description is not explicit-only")
    if sha_file(Path(installed)) != sha_file(Path(template)):
        out.append("installed copy is not byte-equal to the committed template")
    return out


# ---------------------------------------------------------------------------------------------------------------------
# METER (cs3_labels' judgement meter: one JSONL row per booking {"step", "judgements"}; option B's stop 18,125)
# ---------------------------------------------------------------------------------------------------------------------


def meter_rows(meter: Path) -> list[dict[str, Any]]:
    return read_jsonl(meter) if Path(meter).is_file() else []


def tally_4a(meter: Path) -> int:
    return sum(
        int(r.get("judgements", 0))
        for r in meter_rows(meter)
        if str(r.get("step", "")).startswith(METER_STEP)
    )


def do_admit(
    run: Run, step: str, wave: str, meter: Path, hard_stop: int, stop_4a: int = STOP_4A
) -> dict[str, Any]:
    from cs3_labels import meter_spent

    reg = registry(run, step, wave)
    adm = run.root / f"admit-{step}-{wave}.json"
    if adm.exists():
        raise AuthorRefused(f"{adm} exists: a wave is admitted ONCE")
    for lane, rec in reg["lanes"].items():
        if sha_file(Path(rec["shard"])) != rec["shard_sha256"]:
            raise AuthorRefused(f"lane {lane}: shard changed since mint")
    n = sum(int(r["records"]) for r in reg["lanes"].values())
    spent, spent_4a = meter_spent(meter), tally_4a(meter)
    if spent_4a + n > stop_4a:
        raise AuthorRefused(
            f"4a stop: booked {spent_4a} + this wave {n} > {stop_4a} — relay before any further wave"
        )
    if spent + n > hard_stop:
        raise AuthorRefused(f"hard stop: metered {spent} + this wave {n} > {hard_stop}")
    Path(meter).parent.mkdir(parents=True, exist_ok=True)
    with Path(meter).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"step": f"{METER_STEP} {step} {wave}", "judgements": n}) + "\n")
    body = {
        "step": step,
        "wave": wave,
        "judgements": n,
        "agents": len(reg["lanes"]),
        "meter_4a_after": spent_4a + n,
        "meter_total_after": spent + n,
        "told_4a": TOLD_4A,
        "over_told": spent_4a + n > TOLD_4A,
    }
    write_json(adm, body)
    return body


# ---------------------------------------------------------------------------------------------------------------------
# CONFINEMENT POST-CHECK (F-s130-7)
# ---------------------------------------------------------------------------------------------------------------------


def snapshot(watch: Sequence[Path], repo: Path) -> dict[str, Any]:
    from oi608 import rater_postcheck as RP

    os.environ["GIT_OPTIONAL_LOCKS"] = (
        "0"  # the status read must not refresh the checkout's index (a write)
    )
    return RP.snapshot([Path(w) for w in watch], repo=Path(repo))


def _status_paths(status: str) -> set[str]:
    return {ln[3:].split(" -> ")[-1].strip('"') for ln in status.splitlines() if len(ln) > 3}


def postcheck(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    expects: Sequence[str],
    repo: Path,
    minted: set[bytes],
) -> dict[str, Any]:
    """GATING: the watched change set == the declared outputs, and no changed / untracked main-checkout file carries a
    minted id of this run. REPORT-ONLY: the main checkout's git-status and tracked-mtime drift."""
    b, a = before["watched_files"], after["watched_files"]
    changed = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    want = sorted(str(Path(e).resolve()) for e in expects)
    problems = []
    if changed != want:
        problems.append(
            f"watched change set != the {len(want)} declared outputs ({len(changed)} changed,"
            f" {len(set(changed) - set(want))} undeclared, {len(set(want) - set(changed))} missing)"
        )
    moved = sorted(
        k for k, v in after["tracked_mtimes"].items() if before["tracked_mtimes"].get(k) != v
    )
    cand = sorted(_status_paths(after["git_status"]) | set(moved))
    hits = 0
    for rel in cand:
        p = Path(repo) / rel
        try:
            if (
                p.is_file()
                and p.stat().st_size <= 64 * 1024 * 1024
                and set(MINTED.findall(p.read_bytes())) & minted
            ):
                hits += 1
        except OSError:
            continue
    if hits:
        problems.append(f"main-checkout files carrying this run's minted ids: {hits}")
    return {
        "problems": problems,
        "expect_n": len(want),
        "report_only_main_status_changed": before["git_status"] != after["git_status"],
        "report_only_main_tracked_touched": len(moved),
        "main_files_scanned": len(cand),
    }


def minted_ids(run: Run) -> set[bytes]:
    out: set[bytes] = set()
    for u in read_jsonl(run.units_path):
        out.add(str(u["need_id"]).encode())
    for v in run.state()["selection"].values():
        for r in v["roles"]:
            out.add(str(r["qid"]).encode())
    return out


# ---------------------------------------------------------------------------------------------------------------------
# CHECK a wave
# ---------------------------------------------------------------------------------------------------------------------


def do_void(run: Run, step: str, wave: str, reason: str) -> dict[str, Any]:
    """A wave whose post-check FAILED is VOIDED, never checked: its outputs move aside (out/<step>-<wave>.void), a question
    wave's attempts are given back (an environment failure is not the question's), and the next wave of the step re-cuts
    the same records for FRESH agents (booked again on the meter — the cost of the failure is visible, never hidden)."""
    reg = registry(run, step, wave)
    vp = run.root / f"void-{step}-{wave}.json"
    if vp.exists() or (run.root / f"checked-{step}-{wave}.json").exists():
        raise AuthorRefused(f"{step} {wave} is already voided or checked")
    out = run.lo / "out" / f"{step}-{wave}"
    if out.exists():
        out.rename(out.with_name(out.name + ".void"))
    st = run.state()
    n = 0
    if step == "question":
        for rec in reg["lanes"].values():
            for r in read_jsonl(Path(rec["shard"])):
                st["question_attempts"][r["qid"]] = max(
                    0, int(st["question_attempts"].get(r["qid"], 0)) - 1
                )
                n += 1
        run.save_state(st)
    body = {"step": step, "wave": wave, "reason": reason, "attempts_returned": n}
    write_json(vp, body)
    return body


def do_repair_dup_roles(run: Run, *, apply: bool, reason: str) -> dict[str, Any]:
    """Fable csauthor-diag MAJOR-1 repair of a state the pre-fix ride-on guard produced: every qid carried by MORE than one
    role keeps its LOWEST slot (the role whose question may already exist) and loses the others (the higher slots); the next
    `select` refills those slots on units with room. Dry run by default (counts only, nothing written); --apply writes the state
    and a recorded entry (state.repairs + <run>/repair-<n>.json, counts only). Refuses when nothing is duplicated."""
    st = run.state()
    seen: dict[str, tuple[str, int]] = {}
    drop: list[tuple[str, str, int]] = []
    for nid, v in sorted(st["selection"].items()):
        for r in sorted(v["roles"], key=lambda r: int(r["slot"])):
            q = str(r["qid"])
            if q in seen:
                drop.append((nid, q, int(r["slot"])))
            else:
                seen[q] = (nid, int(r["slot"]))
    if not drop:
        raise AuthorRefused("repair-dup-roles: nothing to repair (every role's qid is distinct)")
    body = {
        "duplicated_qids": len({q for _n, q, _s in drop}),
        "roles_removed": len(drop),
        "by_pair": dict(sorted(Counter(next(r["pair"] for r in st["selection"][n]["roles"] if r["qid"] == q)
                                       for n, q, _s in drop).items())),
        "applied": bool(apply),
        "reason": reason,
    }  # fmt: skip
    if apply:
        for nid, q, slot in drop:
            st["selection"][nid]["roles"] = [
                r
                for r in st["selection"][nid]["roles"]
                if not (str(r["qid"]) == q and int(r["slot"]) == slot)
            ]
        st.setdefault("repairs", []).append(
            {k: body[k] for k in ("duplicated_qids", "roles_removed", "by_pair", "reason")}
        )
        run.save_state(st)
        n = len(list(run.root.glob("repair-*.json")))
        write_json(run.root / f"repair-{n + 1:02d}.json", body)
    return body


def do_drop(run: Run, ids_path: Path, reason: str) -> dict[str, Any]:
    """Fable r3 MINOR-B1: move CONTROLLER-NAMED selected units out of the selection (state dropped_units); the next `select`
    gives their roles to spares (new qids, owed questions / verifies). The ids file (a JSON list of need ids) is local-only;
    refuses an unknown or unselected unit, or one already dropped — nothing changes then."""
    require_local(Path(ids_path))
    ids = [str(x) for x in json.loads(Path(ids_path).read_text(encoding="utf-8"))]
    st = run.state()
    if not ids:
        raise AuthorRefused("no unit named")
    for nid in ids:
        if nid in st["dropped_units"]:
            raise AuthorRefused("a named unit is already dropped")
        if nid not in st["selection"]:
            raise AuthorRefused("a named unit is not a selected unit")
    st["dropped_units"] = sorted(set(st["dropped_units"]) | set(ids))
    run.save_state(st)
    n = len(list(run.root.glob("drop-*.json")))
    body = {"dropped": len(ids), "reason": reason, "ids_sha256": sha_file(Path(ids_path))}
    write_json(run.root / f"drop-{n + 1:02d}.json", body)
    return body


def do_check(run: Run, step: str, wave: str) -> dict[str, Any]:
    reg = registry(run, step, wave)
    if (run.root / f"void-{step}-{wave}.json").exists():
        raise AuthorRefused(
            f"{step} {wave} was VOIDED (its post-check failed): cut the next wave instead"
        )
    if (run.root / f"checked-{step}-{wave}.json").exists():
        raise AuthorRefused(f"{step} {wave} is already checked")
    units = run.units()
    st = run.state()
    roles = _roles(st)
    needs = {str(r["need_id"]): r for r in run.accepted("need") if not r.get("refused")}
    key = {"need": "need_id", "question": "qid", "verify": "qid"}[step]
    viol: Counter[str] = Counter()
    accepted: list[dict[str, Any]] = []
    failed: list[str] = []
    missing = 0
    for _lane, rec in sorted(reg["lanes"].items()):
        want = [str(r[key]) for r in read_jsonl(Path(rec["shard"]))]
        out = Path(rec["output"])
        rows = read_jsonl(out) if out.is_file() else []
        got: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            got[str(r.get(key))].append(r)
        for k in sorted(set(got) - set(want)):
            viol["record for an id the shard did not carry"] += len(got[k])
        for k in want:
            rs = got.get(k, [])
            if len(rs) != 1:
                viol["no record" if not rs else "more than one record"] += 1
                missing += not rs
                failed.append(k)
                continue
            r = rs[0]
            if step == "need":
                bad = check_need(r, units[k])
            elif step == "question":
                bad = check_question(r, roles[k], units[roles[k]["need_id"]])
            else:
                bad = check_verify(r)
            viol.update(bad)
            if bad:
                failed.append(k)
            else:
                accepted.append(exact_need_quote(r, units[k]) if step == "need" else r)
    acc_path = run.lo / "accepted" / f"{step}.jsonl"
    prior = run.accepted(step)
    if {str(r[key]) for r in prior} & {str(r[key]) for r in accepted}:
        raise AuthorRefused("a record id is accepted twice (a wave checked twice?)")
    write_jsonl(acc_path, [*prior, *accepted])
    dropped_now = 0
    if step == "need":
        st["failed_needs"] = sorted(set(st.get("failed_needs", [])) | set(failed))
    elif step == "question":
        for q in failed:  # a role at its attempt limit drops its unit
            if int(st["question_attempts"].get(q, 0)) >= MAX_QUESTION_ATTEMPTS and q in roles:
                st["dropped_units"] = sorted(set(st["dropped_units"]) | {roles[q]["need_id"]})
                dropped_now += 1
    else:
        for r in accepted:
            if int(r["grade"]) < 2 and r["qid"] in roles:
                st["dropped_units"] = sorted(
                    set(st["dropped_units"]) | {roles[r["qid"]]["need_id"]}
                )
                dropped_now += 1
        # a malformed verify record is not accepted: the next verify wave re-dispatches it
    run.save_state(st)
    write_json(
        run.root / f"checked-{step}-{wave}.json",
        {"step": step, "wave": wave, "accepted": len(accepted)},
    )
    refusals = (
        Counter(str(r.get("reason")) for r in accepted if r.get("refused"))
        if step == "need"
        else Counter()
    )
    grades = Counter(int(r["grade"]) for r in accepted) if step == "verify" else Counter()
    rep = {
        "step": step,
        "wave": wave,
        "dispatched": sum(len(read_jsonl(Path(r["shard"]))) for r in reg["lanes"].values()),
        "accepted": len(accepted),
        "failed": len(failed),
        "missing_records": missing,
        "violations_by_rule": dict(sorted(viol.items())),
        "refusals_by_reason": dict(sorted(refusals.items())),
        "grades": {str(k): v for k, v in sorted(grades.items())},
        "units_dropped_now": dropped_now,
    }
    if step == "need":
        rep["needs_used"] = len(
            needs
        )  # Fable csauthor-diag MINOR-3: accepted non-refused needs BEFORE this wave (pre-wave)
    return rep


# ---------------------------------------------------------------------------------------------------------------------
# MERGE
# ---------------------------------------------------------------------------------------------------------------------


class Corpus:
    """Canon of every active document with a manifest row + its retrievable chunk spans/languages, read on demand."""

    def __init__(self, conn: Any, derived: Path, docs: Mapping[str, Mapping[str, Any]]) -> None:
        self.conn, self.derived, self.docs = conn, Path(derived), docs
        self._canon: dict[str, str] = {}
        self._chunks: dict[str, list[tuple[int, int, str]]] = {}

    def canon(self, doc_id: str) -> str:
        if doc_id not in self._canon:
            from km.common.spanmap import canon_paths, read_canon_file

            cp, _ = canon_paths(self.derived, str(self.docs[doc_id]["sha256"]))
            self._canon[doc_id] = read_canon_file(cp) if cp.exists() else ""
        return self._canon[doc_id]

    def chunks(self, doc_id: str) -> list[tuple[int, int, str]]:
        if doc_id not in self._chunks:
            from sqlalchemy import text as sql

            rows = self.conn.execute(
                sql(
                    "SELECT char_start, char_end, coalesce(language, 'und') AS l FROM km.chunks"
                    " WHERE doc_id = CAST(:d AS uuid) AND retrievable AND NOT graphic_dropped ORDER BY seq"
                ),
                {"d": doc_id},
            ).all()
            self._chunks[doc_id] = [(int(r[0]), int(r[1]), str(r[2])) for r in rows]
        return self._chunks[doc_id]

    def langs_over(self, doc_id: str, s: int, e: int) -> list[str]:
        return [lang for a, b, lang in self.chunks(doc_id) if a < e and b > s]


def occurrences(corpus: Corpus, quote: str) -> list[tuple[str, int]]:
    out = []
    for d in sorted(corpus.docs):
        c = corpus.canon(d)
        i = c.find(quote)
        while i >= 0:
            out.append((d, i))
            i = c.find(quote, i + 1)
    return out


def _by_doc(spans: Iterable[tuple[str, int, int, str]]) -> dict[str, list[tuple[int, int, str]]]:
    out: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for d, s, e, nid in spans:
        out[d].append((s, e, nid))
    return out


class _UF:
    def __init__(self) -> None:
        self.p: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def build_items(
    run: Run, corpus: Corpus, lists: Mapping[str, Any], by_doc_path: Mapping[str, str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """(pack items without class, queries, families, counts). Joined on minted ids only."""
    import item_audit_row3 as IA

    units, st = run.units(), run.state()
    needs = {str(r["need_id"]): r for r in run.accepted("need") if not r.get("refused")}
    qs = {str(r["qid"]): r for r in run.accepted("question")}
    vs = {str(r["qid"]): r for r in run.accepted("verify")}
    fail = set(lists["fail"])
    big = {str(k): [(int(a), int(b)) for a, b in v] for k, v in lists["big"].items()}
    reachable_cross: set[str] = set()
    items, queries = [], []
    c: Counter[str] = Counter()
    uf = _UF()
    spans: list[tuple[str, int, int, str]] = []
    complete_units = []
    for nid, v in sorted(st["selection"].items()):
        if nid in st["dropped_units"]:
            continue
        roles = v["roles"]
        if not all(r["qid"] in qs and r["qid"] in vs for r in roles):
            c["units_incomplete"] += 1
            continue
        grades = [int(vs[r["qid"]]["grade"]) for r in roles]
        if min(grades) < 2:
            c["units_grade_below_2"] += 1
            continue
        complete_units.append((nid, v, min(grades)))
    for nid, v, grade in complete_units:
        u, n = units[nid], needs[nid]
        quote = str(n["answer_quote"])
        a_doc = str(u["doc_id"])
        a_start = int(u["win_start"]) + str(u["text"]).index(quote)
        gold = [(a_doc, a_start, "anchor")]
        spans.append((a_doc, a_start, a_start + len(quote), nid))
        for d, i in occurrences(corpus, quote):
            if (d, i) == (a_doc, a_start):
                continue
            langs = corpus.langs_over(d, i, i + len(quote))
            spans.append((d, i, i + len(quote), nid))
            if d in fail:
                c["copies_in_gated_failure_docs_skipped"] += 1
            elif langs and set(langs) == {u["lang"]}:
                gold.append((d, i, "copy"))
            else:
                c[
                    "copies_cross_language_not_gold"
                    if langs
                    else "copies_without_retrievable_chunk_not_gold"
                ] += 1
                if langs and not any(a <= i and i + len(quote) <= b for a, b in big.get(d, [])):
                    reachable_cross.add(
                        nid
                    )  # KW0 does not remove this copy: report-only (the imperfection ledger)
        uf.find(nid)
        c["copies_same_language_gold"] += len(gold) - 1
        judgments = [
            {
                "doc": by_doc_path[d],
                "doc_id": d,
                "char_start": s,
                "char_end": s + len(quote),
                "grade": grade,
                "need_group": "g1",
                "need_kind": "code",
                "quote": corpus.canon(d)[s : s + len(quote)],
                "source": src,
            }
            for d, s, src in gold
        ]
        needs_field = [
            {
                "need_group": "g1",
                "need_kind": "code",
                "subject_gloss": n["subject_gloss"],
                "property_asked": n["property_asked"],
                "answer_type": n["answer_type"],
            }
        ]
        for r in v["roles"]:
            item = {
                "id": r["qid"],
                "pair": r["pair"],
                "work": v["work"],
                "q_prose": r["intent"] == "prose",
                "need_id": nid,
                "judgments": json.loads(json.dumps(judgments)),
                "needs": json.loads(json.dumps(needs_field)),
            }
            item["kw0_movable"] = IA.movable_recomputed(item, lists["big"])
            items.append(item)
            q = qs[r["qid"]]
            queries.append(
                {
                    "qid": r["qid"],
                    "query": q["query"],
                    "pair": r["pair"],
                    "language": q["language"],
                    "qlang": q["language"],
                    "need_id": nid,
                }
            )
    # units whose gold / copy spans OVERLAP in any document are one translation family (aligned copies only)
    for _d, grp in _by_doc(spans).items():
        grp.sort()
        end, owner = -1, ""
        for s, e, nid in grp:
            if s < end:
                uf.union(owner, nid)
            if e > end:
                end, owner = e, nid
    fam: dict[str, list[str]] = defaultdict(list)
    for it in items:
        fam[uf.find(str(it["need_id"]))].append(str(it["id"]))
    families = [
        {"family_id": "cs3f-" + sha_bytes(k.encode())[:12], "member_qids": sorted(m)}
        for k, m in sorted(fam.items())
        if len(m) >= 2
    ]
    c["p1_kw0_movable_with_a_cross_language_copy_kw0_leaves_reachable"] = sum(
        1
        for i in items
        if i["kw0_movable"]
        and pair_class(str(i["pair"])) == "P1"
        and i["need_id"] in reachable_cross
    )
    c["families_ge2"] = len(families)
    c["family_members"] = sum(len(f["member_qids"]) for f in families)
    q_need = {str(i["id"]): str(i["need_id"]) for i in items}
    c["families_spanning_units"] = sum(1 for m in fam.values() if len({q_need[q] for q in m}) > 1)
    return items, queries, families, dict(c)


def do_merge(run: Run, conn: Any, lists: Mapping[str, Any], corpus: Corpus, by_doc_path: Mapping[str, str],
             out_dir: Path | None, expect_db: str) -> tuple[int, dict[str, Any]]:  # fmt: skip
    """The write decision reads item_audit_row3.pack_checks as committed (CAP 24, R-130-17; the r1 kit's report-only
    preview-cap seam was REMOVED at the R-130-17 fold). Runline 06's item audit stays the gate of record."""
    import cs3_arms as A
    import item_audit_row3 as IA

    items, queries, families, counts = build_items(run, corpus, lists, by_doc_path)
    keys = A.class_keys(conn, items, expect_db=expect_db)
    for it in items:
        it["class"] = keys[str(it["id"])]
    by_pair = Counter(str(i["pair"]) for i in items)
    short = {p: k - by_pair.get(p, 0) for p, k in IA.NEED.items() if by_pair.get(p, 0) < k}
    pbad, summ = IA.pack_checks(items, set(lists["affected"]))
    pbad = [
        *pbad,
        *IA.duplicate_id_checks(items),
    ]  # Fable csauthor-diag MAJOR-1: items must equal distinct question ids
    cls_vs_pair = sum(1 for i in items if i["class"] != pair_class(str(i["pair"])))
    rep = {
        "items": len(items),
        "by_pair": dict(sorted(by_pair.items())),
        "by_class": dict(sorted(Counter(str(i["class"]) for i in items).items())),
        "short_by_pair": short,
        "class_key_differs_from_pair_class": cls_vs_pair,
        "distinct_ids": len({str(i["id"]) for i in items}),
        "duplicate_ids": len(items) - len({str(i["id"]) for i in items}),
        "pack_checks": pbad or "none",
        "pack_summary": summ,
        **counts,
    }
    need5 = any(x.startswith("I5") for x in pbad)
    need6 = any(x.startswith("I6") for x in pbad)
    if any("q_prose" in x for x in pbad) and not short:
        # Fable csauthor r2 NIT-1: q_prose is a QUESTION property (the role's intent slot, a third prose per stratum) — the
        # recovery is re-authoring questions, never dropping units (by construction every stratum holds its ceil(k/3) prose slots,
        # so this failure means the slots' intents were edited)
        rep["recovery"] = (
            "question re-author (I4 q_prose): re-author questions in their slots' intent; no unit drop"
        )
    if (need5 or need6) and not short:
        # Fable r3 MINOR-B1: strata full but I5 / I6 failing has no wave left to dispatch — suggest the selected units that
        # carry no KW0-movable P1 question (I5) / no anchored question (I6), least movable first (reverse draw rank); the
        # controller names the ones to `drop` and the next select hands their roles to spares (local-only: unit ids)
        affected = set(lists["affected"])
        by_unit: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for it in items:
            by_unit[str(it["need_id"])].append(it)
        rank = {k: int(u["rank"]) for k, u in run.units().items()}

        def useless(nid: str) -> bool:
            its = by_unit[nid]
            mov = any(i["kw0_movable"] and i["class"] == "P1" for i in its)
            # Fable csauthor r2 NIT-2: anchored through GOLD only, as item_audit_row3's I6 counts (`IA.gold`: grade >= 2)
            anch = any(str(j["doc_id"]) in affected for i in its for j in IA.gold(i))
            return (not need5 or not mov) and (not need6 or not anch)

        sug = sorted((n for n in by_unit if useless(n)), key=lambda n: -rank[n])
        write_json(run.lo / "state" / "drop-suggest.json", sug)
        rep["drop_suggested_units"] = len(sug)
        rep["recovery"] = (
            "drop: name units from local-only/state/drop-suggest.json, `drop`, `select`, then question / verify waves"
        )
    if short or pbad:
        return 4, rep
    if out_dir is not None:
        require_local(out_dir)
        rep["pack_sha256"] = write_jsonl(
            Path(out_dir) / "pack.jsonl", sorted(items, key=lambda i: str(i["id"]))
        )
        rep["queries_sha256"] = write_jsonl(
            Path(out_dir) / "queries.jsonl", sorted(queries, key=lambda q: str(q["qid"]))
        )
        rep["families_sha256"] = write_jsonl(Path(out_dir) / "families.jsonl", families)
    return 0, rep


# ---------------------------------------------------------------------------------------------------------------------
# the IO layer of the draw (READ ONLY on the clone)
# ---------------------------------------------------------------------------------------------------------------------

DOCS_SQL = (
    "SELECT doc_id::text AS doc_id, sha256, source_type::text AS source_type, status::text AS status"
    " FROM km.documents WHERE doc_id > CAST(:last AS uuid) ORDER BY doc_id LIMIT 50"
)


def connect_ro(dsn: str, expect_db: str) -> Any:
    from sqlalchemy import create_engine
    from sqlalchemy import text as sql

    eng = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1))
    conn = eng.connect()
    conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
    if conn.execute(sql("SHOW transaction_read_only")).scalar_one() != "on":
        raise AuthorRefused("the transaction is not READ ONLY")
    got = conn.execute(sql("SELECT current_database()")).scalar_one()
    if got != expect_db or got == "km":
        raise AuthorRefused(f"current_database() = {got!r}, expected {expect_db!r} (never km)")
    return conn


def active_docs(conn: Any, manifest: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Active, non-code documents with a manifest row; deploy markers and scan twins excluded (oi341x_draw's rules)."""
    import oi341x_draw as X
    from sqlalchemy import text as sql

    out: dict[str, dict[str, Any]] = {}
    last = "00000000-0000-0000-0000-000000000000"
    while True:
        rows = conn.execute(sql(DOCS_SQL), {"last": last}).mappings().all()
        if not rows:
            return out
        for r in rows:
            last = r["doc_id"]
            m = manifest.get(str(r["sha256"]))
            if r["status"] != "active" or m is None:
                continue
            if str(r["doc_id"])[:8] in X.DEPLOY_MARKER_DOC_ID_PREFIXES or X.is_scan_twin(m):
                continue
            out[str(r["doc_id"])] = {
                **dict(r),
                "path": str(m.get("path")),
                "source_type_manifest": m.get("source_type"),
            }


def build_candidates(
    corpus: Corpus, lists: Mapping[str, Any], seed: int, windows_large: int = 2
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every code fence of every eligible document -> ONE candidate window (a LARGE fence of an affected document: up to
    ``windows_large`` DISJOINT windows, its body split at the line boundary nearest each 1/k point), with its evidence
    language (the UNANIMOUS stored chunk language over the window), tier inputs and distinctive lines."""
    from km.ingest.fences import scan_fences

    aff, fail = set(lists["affected"]), set(lists["fail"])
    big = {str(k): [(int(a), int(b)) for a, b in v] for k, v in lists["big"].items()}
    line_where: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for d in sorted(corpus.docs):
        pos = 0
        for ln in corpus.canon(d).split("\n"):
            if len(ln.strip()) >= DISTINCT_LINE:
                line_where[ln.strip()].append((d, pos))
            pos += len(ln) + 1

    def in_big(d: str, p: int) -> bool:
        return any(a <= p < b for a, b in big.get(d, []))

    c: Counter[str] = Counter()
    cands = []
    for d in sorted(corpus.docs):
        meta = corpus.docs[d]
        if meta["source_type"] == "code" or d in fail:
            c["docs_skipped_code_or_gated_failure"] += 1
            continue
        canon = corpus.canon(d)
        for f in (x for x in scan_fences(canon) if x.kind == "code"):
            c["fences"] += 1
            mov = d in aff and any(a <= f.start and f.end <= b for a, b in big.get(d, []))
            ws = [
                window_of(a, b, canon, seed, f"{d}|{f.start}|{a}")
                for a, b in split_body(f.body_start, f.body_end, canon, windows_large if mov else 1)
            ]
            if not any(ws):
                c["fence_too_thin"] += 1
            for w in ws:
                if w is None:
                    continue
                c["windows"] += 1
                cand = _candidate(
                    corpus, d, meta, f.start, w, (d in aff, mov), line_where, in_big, c
                )
                if cand is not None:
                    cands.append(cand)
    c["candidates"] = len(cands)
    return cands, dict(c)


def split_body(body_start: int, body_end: int, canon: str, k: int) -> list[tuple[int, int]]:
    """``k`` contiguous parts of a fence body, cut at the newline nearest each i/k point (k = 1: the body itself)."""
    if k <= 1:
        return [(body_start, body_end)]
    cuts = [body_start]
    for i in range(1, k):
        mid = body_start + (body_end - body_start) * i // k
        nl = canon.rfind("\n", cuts[-1] + 1, mid + 1)
        if nl <= cuts[-1]:
            continue
        cuts.append(nl + 1)
    cuts.append(body_end)
    return [(a, b) for a, b in zip(cuts, cuts[1:], strict=False) if b > a]


def _candidate(
    corpus: Corpus,
    d: str,
    meta: Mapping[str, Any],
    fence_start: int,
    w: tuple[int, int],
    flags: tuple[bool, bool],
    line_where: Mapping[str, list[tuple[str, int]]],
    in_big: Any,
    c: Counter[str],
) -> dict[str, Any] | None:
    """One window -> a candidate (None when its chunk language is not unanimous and first-class). ``flags`` = (the
    document is affected, the fence is a large fence of it)."""
    affected, mov = flags
    canon = corpus.canon(d)
    langs = corpus.langs_over(d, *w)
    if not langs or len(set(langs)) != 1 or langs[0] not in EV_LANGS:
        c["window_language_not_unanimous_first_class"] += 1
        return None
    lines = distinct_lines(canon[w[0] : w[1]])
    exposed = any(not in_big(od, op) for ln in lines for od, op in line_where.get(ln, []))
    return {
        "doc_id": d,
        "path": meta["path"],
        "work": work(str(meta["path"])),
        "lang": langs[0],
        "fence_start": fence_start,
        "win_start": w[0],
        "win_end": w[1],
        "affected": affected,
        "movable_eligible": mov,
        "clean": mov and not exposed,
        "lines": lines,
    }


def do_draw(
    run: Run,
    corpus: Corpus,
    lists: Mapping[str, Any],
    seed: int,
    cap: int = CAP,
    cap_scope: str = "work",
    windows_large: int = 2,
    dedupe_scope: str = "language",
) -> dict[str, Any]:
    if run.units_path.exists():
        raise AuthorRefused(f"{run.units_path} exists: the draw runs ONCE per run root")
    cands, cc = build_candidates(corpus, lists, seed, windows_large)
    ranked_all = rank_candidates(cands, seed, dedupe_scope)
    want = {"en": EN_UNITS, **{k: L_UNITS for k in L_LANGS}}
    per_lang: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for cnd in ranked_all:
        per_lang[cnd["lang"]].append(cnd)
    # the planned selection over ALL ranked candidates decides the primaries; spares = the next ones in rank order whose
    # work still has room in the planned selection, up to SPARE_SHARE of each language's unit count
    for lst in per_lang.values():
        for i, cnd in enumerate(lst):
            cnd["need_id"] = need_id(seed, cnd["doc_id"], cnd["win_start"])
            cnd["rank"] = i
    sel, stats = plan_selection(per_lang, seed=seed, cap=cap, cap_scope=cap_scope)

    def ck(w: str, lang: str) -> str:
        return w if cap_scope == "work" else f"{w}|{lang}"

    load = Counter(ck(v["work"], v["lang"]) for v in sel.values() for _ in v["roles"])
    units: list[dict[str, Any]] = []
    spare_n: Counter[str] = Counter()
    for lang in EV_LANGS:
        k_sp = math.ceil(want[lang] * SPARE_SHARE)
        cost = 1 if lang == "en" else 2
        rest = [x for x in per_lang.get(lang, []) if x["need_id"] not in sel]
        # spares: first the next ranked candidates whose work still has room, then (if short) any next ranked candidate
        roomy = [x for x in rest if load[ck(x["work"], lang)] + cost <= cap]
        spares = {x["need_id"] for x in (roomy + [x for x in rest if x not in roomy])[:k_sp]}
        spare_n[lang] = len(spares)
        for cnd in per_lang.get(lang, []):
            prim = cnd["need_id"] in sel
            if not prim and cnd["need_id"] not in spares:
                continue
            canon = corpus.canon(cnd["doc_id"])
            fs = int(cnd["fence_start"])
            units.append(
                {
                    **{
                        k: cnd[k]
                        for k in (
                            "need_id",
                            "doc_id",
                            "path",
                            "work",
                            "lang",
                            "win_start",
                            "win_end",
                            "tier",
                        )
                    },
                    "rank": len(units),
                    "primary": prim,
                    "text": canon[cnd["win_start"] : cnd["win_end"]],
                    "context_before": canon[max(0, fs - CONTEXT_CHARS) : fs],
                }
            )
    units_sha = write_jsonl(run.units_path, units)
    meta = {
        "seed": seed,
        "units_sha256": units_sha,
        "cap": cap,
        "cap_scope": cap_scope,
        "windows_large": windows_large,
        "dedupe_scope": dedupe_scope,
    }
    write_json(run.lo / "draw" / "draw-meta.json", meta)
    st = run.state()
    st["selection"] = {}
    run.save_state(st)
    by_tier = Counter((u["lang"], u["tier"], u["primary"]) for u in units)
    return {
        "seed": seed,
        "cap": cap,
        "cap_scope": cap_scope,
        "windows_large": windows_large,
        "dedupe_scope": dedupe_scope,
        "candidate_census": cc,
        "candidates_after_dedupe": len(ranked_all),
        "candidates_by_lang_tier": {
            f"{lang}-T{t}": n
            for (lang, t), n in sorted(Counter((x["lang"], x["tier"]) for x in ranked_all).items())
        },
        "units": len(units),
        "primaries": sum(u["primary"] for u in units),
        "spares": sum(not u["primary"] for u in units),
        "units_by_lang_tier_primary": {
            f"{a}-T{b}-{'P' if c else 'S'}": n for (a, b, c), n in sorted(by_tier.items())
        },
        "planned_selection": stats,
        "planned": planned_counts(sel),
        "units_sha256": units_sha,
    }


def do_extend(
    run: Run,
    corpus: Corpus,
    lists: Mapping[str, Any],
    lang: str,
    n: int,
    expect_units_sha: str | None = None,
) -> dict[str, Any]:
    """DIAG-SITTING (session 130): when a stratum is short and every usable spare of its language sits in a work already at
    the cap, draw the NEXT ``n`` spares of ``lang`` — seeded and deterministic: the SAME candidates and rank as the draw
    (draw-meta's seed / windows_large / dedupe_scope), every drawn unit skipped, only candidates whose work has room under the
    CURRENT selection (each pick reserving its own cost: 1 question for en, 2 for zh / es / ru), appended as spares after every
    existing rank. Refuses (nothing written) unless ``n`` such candidates exist. Records the extension in draw-meta (and the
    new units sha256); the next `need` wave dispatches exactly the new units."""
    if lang not in EV_LANGS or int(n) < 1:
        raise AuthorRefused(f"extend: lang in {EV_LANGS}, n >= 1")
    # Fable csauthor-diag MINOR-1: not idempotent by itself — refuse a second extension while an earlier one's units have no need
    # record yet (an accidental double run would pay for spares nobody needs), and optionally pin the units file it extends
    if expect_units_sha is not None and sha_file(run.units_path) != expect_units_sha:
        raise AuthorRefused(
            "extend: units.jsonl is not at the expected units sha256 — nothing written"
        )
    done = {str(r["need_id"]) for r in run.accepted("need")} | set(
        run.state().get("failed_needs", [])
    )
    pending = [
        u
        for u in read_jsonl(run.units_path)
        if u.get("extension") is not None and str(u["need_id"]) not in done
    ]
    if pending:
        raise AuthorRefused(
            f"extend: {len(pending)} units of an earlier extension have no need record yet — run their need wave first"
        )
    meta = run.draw_meta()
    seed, cap, scope = (
        int(meta["seed"]),
        int(meta.get("cap", CAP)),
        str(meta.get("cap_scope", "work")),
    )
    cands, _cc = build_candidates(corpus, lists, seed, int(meta.get("windows_large", 2)))
    ranked = [
        c
        for c in rank_candidates(cands, seed, str(meta.get("dedupe_scope", "language")))
        if c["lang"] == lang
    ]
    units = read_jsonl(run.units_path)
    have = {str(u["need_id"]) for u in units}

    def ck(w: str, lg: str) -> str:
        return w if scope == "work" else f"{w}|{lg}"

    sel = run.state()["selection"]
    load = Counter(ck(v["work"], v["lang"]) for v in sel.values() for _ in v["roles"])
    cost = 1 if lang == "en" else 2
    picks = []
    for c in ranked:
        nid = need_id(seed, c["doc_id"], c["win_start"])
        if nid in have or load[ck(c["work"], lang)] + cost > cap:
            continue
        load[ck(c["work"], lang)] += cost
        picks.append(dict(c, need_id=nid))
        if len(picks) == int(n):
            break
    if len(picks) < int(n):
        raise AuthorRefused(
            f"extend: no candidate set of {n} {lang} spares with room (only {len(picks)}): nothing written"
        )
    top = max(int(u["rank"]) for u in units) if units else -1
    for i, c in enumerate(picks, start=1):
        canon = corpus.canon(c["doc_id"])
        fs = int(c["fence_start"])
        units.append(
            {
                **{
                    k: c[k]
                    for k in (
                        "need_id",
                        "doc_id",
                        "path",
                        "work",
                        "lang",
                        "win_start",
                        "win_end",
                        "tier",
                    )
                },
                "rank": top + i,
                "primary": False,
                "extension": len(meta.get("extensions", [])) + 1,
                "text": canon[c["win_start"] : c["win_end"]],
                "context_before": canon[max(0, fs - CONTEXT_CHARS) : fs],
            }
        )
    sha = write_jsonl(run.units_path, units)
    meta["units_sha256"] = sha
    meta.setdefault("extensions", []).append(
        {"lang": lang, "requested": int(n), "added": len(picks), "units_sha256": sha}
    )
    write_json(run.lo / "draw" / "draw-meta.json", meta)
    by_tier = Counter(int(c["tier"]) for c in picks)
    return {"lang": lang, "added": len(picks), "by_tier": {f"T{k}": v for k, v in sorted(by_tier.items())}, "units_sha256": sha,
            "units_total": len(units)}  # fmt: skip


# ---------------------------------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------------------------------


def _manifest(p: Path) -> dict[str, dict[str, Any]]:
    return {
        str(e["sha256"]): e
        for e in json.loads(Path(p).read_text(encoding="utf-8"))["files"]
        if e.get("sha256")
    }


def _open_corpus(args: argparse.Namespace) -> tuple[Any, Corpus, dict[str, Any], dict[str, str]]:
    from km.common.config import load_config

    cfg = load_config()
    dsn = os.environ.get("KM_DATABASE_URL") or cfg.database_url
    if not dsn:
        raise AuthorRefused("no DSN")
    conn = connect_ro(dsn, args.expect_db)
    man = _manifest(args.manifest)
    docs = active_docs(conn, man)
    derived = Path(cfg.toml.get("paths", {}).get("derived", "/srv/km/derived"))
    lists = json.loads(Path(args.lists).read_text(encoding="utf-8"))
    return conn, Corpus(conn, derived, docs), lists, {d: str(v["path"]) for d, v in docs.items()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    names = ("draw", "select", "shards", "mint", "admit", "snapshot", "postcheck", "check", "merge", "tally",
             "dispatch-texts", "check-installed", "void", "drop", "extend", "repair-dup-roles")  # fmt: skip
    for name in names:
        p = sub.add_parser(name)
        if name not in ("tally", "check-installed"):
            p.add_argument("--run-root", type=Path, required=True)
        if name in ("draw", "merge", "extend"):
            p.add_argument("--expect-db", default="km_codesplit")
            p.add_argument("--lists", type=Path, required=True)
            p.add_argument("--manifest", type=Path, required=True)
        if name in (
            "shards",
            "mint",
            "admit",
            "postcheck",
            "check",
            "snapshot",
            "dispatch-texts",
            "void",
        ):
            p.add_argument("--step", choices=STEPS, required=True)
            p.add_argument("--wave", required=True)
        if name in ("draw", "select", "shards", "check", "merge", "admit", "postcheck"):
            p.add_argument("--report", type=Path, default=None)
    sub.choices["draw"].add_argument("--seed", type=int, default=1304)
    sub.choices["draw"].add_argument(
        "--cap", type=int, default=CAP, help="item_audit I4's per-work cap (default CAP, R-130-17)"
    )
    sub.choices["draw"].add_argument("--cap-scope", choices=("work", "work_lang"), default="work")
    sub.choices["draw"].add_argument("--windows-large", type=int, choices=(1, 2), default=2)
    sub.choices["draw"].add_argument(
        "--dedupe-scope", choices=("language", "all"), default="language"
    )
    sub.choices["shards"].add_argument("--lanes", type=int, default=LANES_MAX)
    sub.choices["mint"].add_argument("--scratch-root", type=Path, required=True)
    sub.choices["void"].add_argument("--reason", required=True)
    sub.choices["extend"].add_argument("--lang", choices=EV_LANGS, required=True)
    sub.choices["extend"].add_argument("--n", type=int, required=True)
    sub.choices["extend"].add_argument(
        "--expect-units-sha", default=None, help="refuse unless units.jsonl has this sha256"
    )
    sub.choices["repair-dup-roles"].add_argument("--apply", action="store_true")
    sub.choices["repair-dup-roles"].add_argument("--reason", required=True)
    sub.choices["drop"].add_argument(
        "--ids", type=Path, required=True, help="local-only JSON list of need ids"
    )
    sub.choices["drop"].add_argument("--reason", required=True)
    sub.choices["dispatch-texts"].add_argument(
        "--text", type=Path, required=True, help="the committed D-*-CS3.txt"
    )
    sub.choices["dispatch-texts"].add_argument("--out-dir", type=Path, required=True)
    sub.choices["check-installed"].add_argument("--installed", type=Path, required=True)
    for name in ("admit", "tally"):
        sub.choices[name].add_argument("--meter", type=Path, required=True)
    sub.choices["admit"].add_argument("--hard-stop", type=int, default=None)
    for name in ("snapshot", "postcheck"):
        sub.choices[name].add_argument(
            "--repo", type=Path, default=Path(__file__).resolve().parents[2]
        )
    sub.choices["merge"].add_argument("--out-dir", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        rep: dict[str, Any]
        rc = 0
        if a.cmd == "check-installed":
            problems = agent_definition_problems(a.installed)
            print(json.dumps({"installed": str(a.installed), "problems": problems}, sort_keys=True))
            return 1 if problems else 0
        if a.cmd == "tally":
            rep = {
                "4a_judgements_booked": tally_4a(a.meter),
                "told_4a": TOLD_4A,
                "stop_4a": STOP_4A,
            }
            print(json.dumps(rep, sort_keys=True))
            return 0
        run = Run(a.run_root)
        require_local(run.lo)
        if a.cmd in ("draw", "merge", "extend"):
            conn, corpus, lists, paths = _open_corpus(a)
            try:
                if a.cmd == "extend":
                    rep = do_extend(
                        run, corpus, lists, a.lang, a.n, expect_units_sha=a.expect_units_sha
                    )
                elif a.cmd == "draw":
                    rep = do_draw(
                        run,
                        corpus,
                        lists,
                        a.seed,
                        a.cap,
                        a.cap_scope,
                        a.windows_large,
                        a.dedupe_scope,
                    )
                else:
                    rc, rep = do_merge(run, conn, lists, corpus, paths, a.out_dir, a.expect_db)
            finally:
                conn.rollback()
                conn.close()
        elif a.cmd == "select":
            rep = do_select(run)
        elif a.cmd == "repair-dup-roles":
            rep = do_repair_dup_roles(run, apply=a.apply, reason=a.reason)
        elif a.cmd == "drop":
            rep = do_drop(run, a.ids, a.reason)
        elif a.cmd == "void":
            rep = do_void(run, a.step, a.wave, a.reason)
        elif a.cmd == "dispatch-texts":
            rep = fill_dispatch(run, a.step, a.wave, a.text, a.out_dir)
        elif a.cmd == "shards":
            rep = do_shards(run, a.step, a.wave, a.lanes)
        elif a.cmd == "mint":
            reg = do_mint(run, a.step, a.wave, a.scratch_root)
            rep = {"step": a.step, "wave": a.wave, "lanes": len(reg["lanes"]),
                   "records": sum(r["records"] for r in reg["lanes"].values())}  # fmt: skip
        elif a.cmd == "admit":
            from cs3_labels import OPTION_B_HARD_STOP

            rep = do_admit(run, a.step, a.wave, a.meter, a.hard_stop or OPTION_B_HARD_STOP)
        elif a.cmd == "snapshot":
            reg = registry(run, a.step, a.wave)
            snap = snapshot([run.root, Path(reg["scratch_root"])], a.repo)
            write_json(run.root / f"snapshot-{a.step}-{a.wave}.json", snap)
            rep = {
                "snapshot": f"snapshot-{a.step}-{a.wave}.json",
                "watched_files": len(snap["watched_files"]),
            }
        elif a.cmd == "postcheck":
            reg = registry(run, a.step, a.wave)
            snap_path = run.root / f"snapshot-{a.step}-{a.wave}.json"
            before = json.loads(snap_path.read_text(encoding="utf-8"))
            after = snapshot([run.root, Path(reg["scratch_root"])], a.repo)
            after["watched_files"].pop(
                str(snap_path.resolve()), None
            )  # the one controller write after the snapshot
            rep = postcheck(
                before, after, [r["output"] for r in reg["lanes"].values()], a.repo, minted_ids(run)
            )
            rc = 1 if rep["problems"] else 0
        else:
            rep = do_check(run, a.step, a.wave)
        if getattr(a, "report", None):
            write_json(a.report, rep)
        print(json.dumps(rep, sort_keys=True, ensure_ascii=False))
        return rc
    except AuthorRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
