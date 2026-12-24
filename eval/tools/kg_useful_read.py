"""Session 114 lane L-KG — the PURE reader over kg_useful.py's answers (PLAN rev 1 rows 2-4 + the Fable r1 folds).

No database, no model. REPORT-ONLY: counts with their n, no verdict, no bar.

ATTRIBUTION (row 2). Sentence unit = the production citation checker's (``post_checks._extract_sentences``); ``[n]`` is
resolved through the answer's OWN ``citations`` map (the in-process ``AskOutcome.citations``), never the trace's cite_id
(PLAN P-A). A chunk's SOURCES under ``union_quotas`` = the arms whose OWN rank <= ``stages.fusion_params.pool_quotas[arm]``
(the rule of ``km.retrieval.pool.build_rerank_pool``). Under ``rrf_truncate`` (arm S) there are no quotas: the sources are
the arms that VOTED for the chunk (``stages.arms`` membership) and the class carries the prefix ``votes:`` — never pooled
with membership classes. Chunk class: ``dense`` if any dense arm admitted it, else ``kw`` / ``kg`` / ``kw+kg``; a page cite
is ``page``. A sentence whose cites fall in more than one class is ``mixed`` — never exclusive (fold 4).

USEFULNESS (row 3). U1: a cited chunk is useful when it overlaps a grade >= 2 unit of its question (same doc + overlapping
span — ``rp_readings._overlaps``'s rule). ONE unit (fold 4): (question, family, class). ``family`` = lane L-TX's map
(doc sha256 -> family id) when given, else the document itself (the population is then labelled ``uncollapsed``).
Evidence class (R-114-6) = the pack's AUTHORED question language x the cited DOCUMENT language: P1 en -> {ru, zh, es};
P2 en -> other non-en (incl. und / mixed) AND non-en -> non-en; P3 non-en -> en; ``en-en`` outside the classes. A P1 unit
whose family HAS an English member is printed on its own line ``P1 (English sibling exists)`` — never dropped (fold 6).
Page-cited sentences are their OWN report-only line, outside P1-P3 (fold 5, controller choice).

READINGS (row 4). R1 within ULG: useful units by sentence class x evidence class. R2 (fold 3): ONLY on the MOVABLE questions
(their 12-passage selection differs between the two arms, from the traces), listed by qid; the null = ULG vs ULG2 on every
other question. Contrasts ULG vs UG, ULG vs UL, UL vs UG (head-to-head). R3 (fold 2): the reader-mechanism known-worse
(URG / ULR — random chunks, expected never selected) and the NEAR-MISS known-worse ULN (kg slot = dense ranks 76-95).

SESSION 115 (lane L-KG, the s114 REPORT §8 resume list; SESSION-PLAN §4 NIT 4 — no PREREG, the PLAN is the rule set and
these reader rows are FROZEN before any U2 label exists):
  ``--alignment-map`` (repeatable; L-TX's per-passage map, format pinned in oi341x_fliprules.load_alignment_map, every file
     sha256 recorded; the merged set re-checked for unbridged groups). The unit becomes (question, alignment GROUP, class):
     the group is keyed off the GRADE >= 2 GOLD UNIT the useful cite overlaps (the maps are generated from the packs'
     judgments — rp_family align-map --pack), never the chunk span; a chunk overlapping two aligned passages credits both.
     An UNMAPPED gold unit is its OWN passage unit (the governed fliprules semantics) — never folded into its family:
     D-IMPL-322 "collapse only ALIGNED passage copies, never a whole document or family". The whole-family population is
     kept only as the report-only known-worse ``family_whole_report_only``. ``--alignment-map-nobridge`` adds the TWO-MAP
     rule: a question whose per-answer unit counts differ between the bridged and no-bridge maps is alignment-SENSITIVE.
  FAMILY-LANGS JOIN: family id -> member languages from the family map's META (``documents[sha].language``, the km
     document language), NOT the manifest (its ``language`` is None on 70 of the 188 family documents — counted by
     ``family_langs_crosscheck`` in the s115 run). Drives the "P1 (English sibling exists)" line; the label-based
     fallback applies only to a family-less document.
  U2 KIT v2: the NEED's seed document path -> sha256 (manifest) -> family, for the canary donor rule (different need,
     different family key, different SHARD); item ids never hash the arm; <= 3 shards by question; repeat items.
  U2 READER: labels joined through the key; canaries per shard (a shard whose canary miss rate exceeds the FROZEN
     ``canary_void_rate`` is voided), repeat agreement, useful sentences per arm by evidence line x sentence class.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

EVAL_TOOLS = Path(__file__).resolve().parent
if str(EVAL_TOOLS) not in sys.path:
    sys.path.insert(0, str(EVAL_TOOLS))

import oi341x_fliprules as fl  # noqa: E402  (the pinned alignment-map semantics — reused, never reimplemented)

FIRST_CLASS_NON_EN = frozenset({"ru", "zh", "es"})
DENSE_ARMS = ("dense_text", "dense_visual")
CITE_RE = re.compile(r"\[(\d+)\]")
CLASS_ORDER = ("P1", "P1 (English sibling exists)", "P2", "P3", "en-en")
CONTRASTS = (("ULG", "UG"), ("ULG", "UL"), ("UL", "UG"))


# ------------------------------------------------------------------------------------------------------ attribution


def chunk_sources(stages: Mapping[str, Any], chunk_id: str) -> tuple[frozenset[str], bool]:
    """(the arms that brought ``chunk_id`` into the pool, is_membership). Membership = own rank <= that arm's quota
    (union_quotas); without pool_quotas (rrf_truncate) = the arms that carry it at all (votes, is_membership False)."""
    arms = stages.get("arms") or {}
    quotas = (stages.get("fusion_params") or {}).get("pool_quotas")
    out = set()
    for arm, cands in arms.items():
        for c in cands:
            if str(c.get("chunk_id")) != chunk_id:
                continue
            if quotas is None:
                out.add(arm)
            elif int(quotas.get(arm, 0)) > 0 and int(c.get("rank", 10**9)) <= int(quotas[arm]):
                out.add(arm)
    return frozenset(out), quotas is not None


def source_class(sources: Iterable[str], membership: bool = True) -> str:
    s = set(sources)
    if not s:
        cls = "none"
    elif s & set(DENSE_ARMS):
        cls = "dense"
    else:
        cls = "+".join(x for x, a in (("kw", "fts"), ("kg", "kg")) if a in s) or "other"
    return cls if membership else f"votes:{cls}"


def sentence_rows(answer: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every checkable sentence of one answer with its cites resolved and classed."""
    from km.retrieval.post_checks import _extract_sentences

    by_id = {int(c["cite_id"]): c for c in answer.get("citations") or []}
    stages = answer.get("stages") or {}
    out = []
    for i, s in enumerate(_extract_sentences(answer.get("markdown") or "")):
        ns = [int(m) for m in CITE_RE.findall(s.text)]
        cites = []
        for n in ns:
            c = by_id.get(n)
            if c is None:
                cites.append({"n": n, "kind": "unresolved", "class": "unresolved"})
            elif c["kind"] == "page":
                cites.append({"n": n, "kind": "page", "ref_id": c["ref_id"], "class": "page"})
            else:
                src, mem = chunk_sources(stages, c["ref_id"])
                cites.append(
                    {
                        "n": n,
                        "kind": "chunk",
                        "ref_id": c["ref_id"],
                        "sources": sorted(src),
                        "class": source_class(src, mem),
                    }
                )
        classes = {c["class"] for c in cites}
        scls = "uncited" if not cites else (next(iter(classes)) if len(classes) == 1 else "mixed")
        out.append({"i": i, "text": s.text, "cites": cites, "class": scls})
    return out


# ------------------------------------------------------------------------------------------------------ usefulness


def overlaps(chunk: Mapping[str, Any], unit: Mapping[str, Any]) -> bool:
    return (
        chunk.get("doc") is not None
        and chunk.get("doc") == unit.get("doc")
        and max(int(chunk["char_start"]), int(unit["char_start"]))
        < min(int(chunk["char_end"]), int(unit["char_end"]))
    )


def evidence_class(q_language: str | None, doc_language: str | None) -> str:
    d = doc_language or "und"
    if q_language == "en":
        if d == "en":
            return "en-en"
        return "P1" if d in FIRST_CLASS_NON_EN else "P2"
    return "P3" if d == "en" else "P2"


def load_units(gold_paths: Iterable[Path]) -> dict[str, list[dict[str, Any]]]:
    units: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in gold_paths:
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            for j in r.get("judgments", []):
                if int(j.get("grade", 0)) >= 2:
                    u = {
                        "doc": j["doc"],
                        "char_start": int(j["char_start"]),
                        "char_end": int(j["char_end"]),
                        "doc_language": j.get("doc_language"),
                    }
                    if u not in units[r["id"]]:
                        units[r["id"]].append(u)
    return dict(units)


def family_langs_from_meta(
    meta: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, set[str]]]:
    """(doc sha256 -> family id, family id -> member languages) from the family map's META file (``documents``)."""
    fam: dict[str, str] = {}
    langs: dict[str, set[str]] = defaultdict(set)
    for sha, d in (meta.get("documents") or {}).items():
        fam[str(sha)] = str(d["family"])
        if d.get("language"):
            langs[str(d["family"])].add(str(d["language"]))
    return fam, dict(langs)


def family_langs_from_manifest(
    family_of: Mapping[str, str], manifest_lang: Mapping[str, str | None]
) -> dict[str, set[str]]:
    """The KNOWN-WORSE route (kept for the test and the cross-check): member languages from the manifest ``language``."""
    langs: dict[str, set[str]] = defaultdict(set)
    for sha, f in family_of.items():
        lg = manifest_lang.get(sha)
        if lg:
            langs[f].add(str(lg))
    return dict(langs)


def family_lang_crosscheck(
    meta: Mapping[str, Any],
    manifest_lang: Mapping[str, str | None],
    answer_lang: Mapping[str, str | None],
) -> dict[str, dict[str, int]]:
    """Counts only: the meta language against the manifest and against the answers' cited ``doc_language``."""
    mm: Counter = Counter()
    ma: Counter = Counter()
    for sha, d in (meta.get("documents") or {}).items():
        lg = d.get("language")
        if sha not in manifest_lang:
            mm["manifest_absent"] += 1
        elif manifest_lang[sha] is None:
            mm["manifest_none"] += 1
        else:
            mm["agree" if manifest_lang[sha] == lg else "disagree"] += 1
        if sha not in answer_lang:
            ma["not_cited"] += 1
        else:
            ma["agree" if answer_lang[sha] == lg else "disagree"] += 1
    return {
        "meta_vs_manifest": {
            k: mm.get(k, 0) for k in ("agree", "manifest_none", "disagree", "manifest_absent")
        },
        "meta_vs_answers": {k: ma.get(k, 0) for k in ("agree", "disagree", "not_cited")},
    }


AlignRows = Mapping[str, Sequence[Mapping[str, Any]]]


def load_alignment_maps(
    paths: Iterable[Path],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Every ``--alignment-map`` file through the PINNED loader (malformed / unbridged refuse), rows merged with EXACT
    duplicate rows (same doc, span and group — one atom written by two maps over the same documents) kept once and
    counted, and the MERGED set re-checked for an unbridged same-document group. Returns (rows by doc sha256, one record
    per file, each with ``duplicate_rows_dropped``)."""
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, int, int, str]] = set()
    recs = []
    for p in paths:
        r, rec = fl.load_alignment_map(Path(p))
        dup = 0
        for sha, v in r.items():
            for row in v:
                k = (sha, int(row["char_start"]), int(row["char_end"]), str(row["group"]))
                if k in seen:
                    dup += 1
                    continue
                seen.add(k)
                rows[sha].append(row)
        recs.append({**rec, "duplicate_rows_dropped": dup})
    fl._check_bridged(cast(Any, rows))  # noqa: SLF001 (the pinned guard, reused)
    return dict(rows), recs


def passage_key(sha: str, unit: Mapping[str, Any], align_rows: AlignRows) -> tuple[str, bool]:
    """(the gold unit's passage key, mapped?). The alignment group of the map rows its span overlaps (two groups refuse,
    fliprules.alignment_key); an unmapped unit is its OWN passage (sha + span) — never its family (D-IMPL-322)."""
    cs, ce = int(unit["char_start"]), int(unit["char_end"])
    g = fl.alignment_key(
        {"doc_sha256": sha, "char_start": cs, "char_end": ce}, cast(Any, align_rows), {}
    )
    return (g, True) if g is not None else (f"unit:{sha}:{cs}:{ce}", False)


def english_sibling(
    qid: str, family: str, family_langs: Mapping[str, set[str]], units: Mapping[str, list]
) -> bool:
    """Does the family have an English member? From L-TX's map when given (family -> member languages), else the
    label-based partial (the question has a grade >= 2 unit in an English document, PLAN P-G)."""
    if family in family_langs:
        return "en" in family_langs[family]
    return any(u.get("doc_language") == "en" for u in units.get(qid, []))


def answer_units(
    answer: Mapping[str, Any],
    units: Mapping[str, list[dict[str, Any]]],
    family_of: Mapping[str, str],
    family_langs: Mapping[str, set[str]],
    judged: set[tuple[str, str]] | None = None,
    align_rows: AlignRows | None = None,
) -> dict[str, Any]:
    """The answer's useful units: {(family, sentence class, evidence line)} + the page line + the UNSCORED cites.
    A cited chunk that overlaps no grade >= 2 unit is "not useful" ONLY when it was judged for this question; an unjudged
    one is unscored (a top-up request), never silently counted as not useful (the lower-band trap). ``judged`` None =
    every labelled question's cites count as judged (tests / a fully topped-up pack)."""
    qid = str(answer["qid"])
    qunits = units.get(qid)
    chunks = answer.get("chunks") or {}
    got: set[tuple[str, str, str]] = set()
    cite_level: set[tuple[str, str, str]] = (
        set()
    )  # report-only (D-7): (family, the chunk's OWN class, evidence line)
    page_sentences = 0
    unscored: set[str] = set()
    coverage: dict[tuple[str, str, int, int], bool] = {}
    for s in sentence_rows(answer):
        if s["class"] == "page":
            page_sentences += 1
            continue
        for c in s["cites"]:
            if c["kind"] != "chunk":
                continue
            meta = chunks.get(c["ref_id"])
            if meta is None or qunits is None:
                unscored.add(c["ref_id"])
                continue
            hit = [u for u in qunits if overlaps(meta, u)]
            if not hit:
                if judged is not None and (qid, c["ref_id"]) not in judged:
                    unscored.add(c["ref_id"])
                continue
            sha = str(meta.get("sha256"))
            fam = family_of.get(sha, f"doc:{sha}")
            ev = evidence_class(answer.get("language"), meta.get("doc_language"))
            if ev == "P1" and english_sibling(qid, fam, family_langs, units):
                ev = "P1 (English sibling exists)"
            if align_rows is None:
                keys = [fam]
            else:
                keys = []
                for u in hit:
                    k, mapped = passage_key(sha, u, align_rows)
                    keys.append(k)
                    coverage[(sha, qid, int(u["char_start"]), int(u["char_end"]))] = mapped
            for k in keys:
                got.add((k, s["class"], ev))
                cite_level.add((k, c["class"], ev))
    return {
        "units": got,
        "cite_units": cite_level,
        "coverage": coverage,
        "page_sentences": page_sentences,
        "unscored_cites": sorted(unscored),
    }


# --------------------------------------------------------------------------------------------------------- readings


def selected_chunks(answer: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(
        str(s["chunk_id"])
        for s in answer.get("selected") or []
        if "cite_id" in s and "chunk_id" in s
    )


def by_qid_arm(answers: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Mapping[str, Any]]]:
    out: dict[str, dict[str, Mapping[str, Any]]] = defaultdict(dict)
    for a in answers:
        out[str(a["qid"])][str(a["arm"])] = a
    return dict(out)


def movable(grid: Mapping[str, Mapping[str, Mapping[str, Any]]], a: str, b: str) -> list[str]:
    """Questions whose 12-passage SELECTION differs between arms a and b (from the persisted traces)."""
    return sorted(
        q
        for q, arms in grid.items()
        if a in arms and b in arms and selected_chunks(arms[a]) != selected_chunks(arms[b])
    )


def question_class(q_language: str | None, pair: str | None) -> str:
    ev = (pair or "-").split("-")[-1]
    return evidence_class(q_language, ev)


def build_report(
    answers: list[dict[str, Any]],
    units: Mapping[str, list[dict[str, Any]]],
    family_of: Mapping[str, str] | None = None,
    family_langs: Mapping[str, set[str]] | None = None,
    judged: set[tuple[str, str]] | None = None,
    align_rows: AlignRows | None = None,
    align_rows_nobridge: AlignRows | None = None,
) -> dict[str, Any]:
    fam = dict(family_of or {})
    flangs = dict(family_langs or {})
    grid = by_qid_arm(answers)
    au = {
        (str(a["qid"]), str(a["arm"])): answer_units(a, units, fam, flangs, judged, align_rows)
        for a in answers
    }
    population = (
        "alignment_collapsed"
        if align_rows is not None
        else ("family_whole_report_only" if fam else "uncollapsed")
    )
    rep: dict[str, Any] = {
        "population": population,
        "questions": len(grid),
        "answers": len(answers),
        "labelled_questions": sum(1 for q in grid if q in units),
    }
    # R1 within ULG (and every arm, for the known-worse lines)
    r1: dict[str, dict[str, dict[str, int]]] = {}
    for arm in sorted({str(a["arm"]) for a in answers}):
        tab: dict[str, Counter] = defaultdict(Counter)
        pages = 0
        for (_q, a), v in au.items():
            if a != arm:
                continue
            pages += v["page_sentences"]
            for _f, scls, ev in v["units"]:
                tab[ev][scls] += 1
        r1[arm] = {ev: dict(tab[ev]) for ev in CLASS_ORDER if ev in tab}
        r1[arm]["page (report-only, outside P1-P3)"] = {"sentences": pages}
    rep["R1_useful_units_by_class"] = r1
    # D-7 (controller): REPORT-ONLY cite-level line — each useful cited chunk credited to its OWN source class, one unit per
    # (question, family, class), whatever else its sentence cites. Fold 4's sentence rule stays the strict R1.
    r1b: dict[str, dict[str, dict[str, int]]] = {}
    for arm in sorted({str(a["arm"]) for a in answers}):
        tab = defaultdict(Counter)
        for (_q, a), v in au.items():
            if a == arm:
                for _f, ccls, ev in v["cite_units"]:
                    tab[ev][ccls] += 1
        r1b[arm] = {ev: dict(tab[ev]) for ev in CLASS_ORDER if ev in tab}
    rep["R1b_cite_level_useful_report_only"] = r1b
    # R2 on the movable questions, with the ULG vs ULG2 null elsewhere
    r2: dict[str, Any] = {}
    for a, b in CONTRASTS:
        mv = movable(grid, a, b)
        rows = []
        for q in mv:
            ua = {u[0] for u in au.get((q, a), {"units": set()})["units"]}
            ub = {u[0] for u in au.get((q, b), {"units": set()})["units"]}
            lab = q in units
            verdict = (
                "unlabelled"
                if not lab
                else (
                    "better"
                    if ua - ub and not ub - ua
                    else "worse"
                    if ub - ua and not ua - ub
                    else "equal"
                    if ua == ub
                    else "both-ways"
                )
            )
            qa = grid[q][a]
            rows.append(
                {
                    "qid": q,
                    "class": question_class(qa.get("language"), qa.get("pair")),
                    a: len(ua),
                    b: len(ub),
                    "reading": verdict,
                }
            )
        r2[f"{a}_vs_{b}"] = {
            "movable_n": len(mv),
            "rows": rows,
            "by_reading": dict(Counter(r["reading"] for r in rows)),
        }
    null_q = [
        q
        for q, arms in grid.items()
        if "ULG" in arms
        and "ULG2" in arms
        and q not in set(movable(grid, "ULG", "UL")) | set(movable(grid, "ULG", "UG"))
    ]
    null_diff = 0
    null_lab = 0
    for q in null_q:
        if q not in units:
            continue
        null_lab += 1
        ua = {u[0] for u in au[(q, "ULG")]["units"]}
        ub = {u[0] for u in au[(q, "ULG2")]["units"]}
        null_diff += int(ua != ub)
    rep["R2_marginal_on_movable"] = r2
    rep["R2_null_ULG_vs_ULG2"] = {
        "questions": len(null_q),
        "labelled": null_lab,
        "useful_units_differ": null_diff,
        "selection_differs": len(movable({q: grid[q] for q in null_q}, "ULG", "ULG2")),
    }
    # R3 exclusive useful units per arm (the reader-mechanism and near-miss known-worse)
    r3 = {}
    for arm in ("ULG", "URG", "ULR", "ULN"):
        c = Counter()
        for (_q, a), v in au.items():
            if a == arm:
                for _f, scls, _ev in v["units"]:
                    c[scls] += 1
        r3[arm] = {
            "kw": c.get("kw", 0),
            "kg": c.get("kg", 0),
            "kw+kg": c.get("kw+kg", 0),
            "mixed": c.get("mixed", 0),
        }
    rep["R3_exclusive_useful_units"] = r3
    if align_rows is not None:
        cov: dict[tuple[str, str, int, int], bool] = {}
        for v in au.values():
            cov.update(v["coverage"])
        rep["alignment_coverage"] = {
            "mapped": sum(1 for m in cov.values() if m),
            "unmapped": sum(1 for m in cov.values() if not m),
        }
    if align_rows_nobridge is not None:
        if align_rows is None:
            raise ValueError(
                "--alignment-map-nobridge needs --alignment-map (the two-map rule compares the pair)"
            )
        rep["two_map"] = _two_map(
            answers, units, fam, flangs, judged, au, align_rows_nobridge, grid
        )
    rep["topup_unscored_cites"] = sum(len(v["unscored_cites"]) for v in au.values())
    rep["topup_unscored_pairs"] = sorted(
        {(q, c) for (q, _a), v in au.items() for c in v["unscored_cites"]}
    )
    rep["topup_unscored_pairs_n_labelled_questions"] = sum(
        1 for q, _c in rep["topup_unscored_pairs"] if q in units
    )
    return rep


def _unit_counts(v: Mapping[str, Any]) -> tuple[Counter, Counter]:
    return (
        Counter((sc, ev) for _k, sc, ev in v["units"]),
        Counter((cc, ev) for _k, cc, ev in v["cite_units"]),
    )


def _two_map(
    answers: list[dict[str, Any]],
    units: Mapping[str, list[dict[str, Any]]],
    fam: Mapping[str, str],
    flangs: Mapping[str, set[str]],
    judged: set[tuple[str, str]] | None,
    au_bridged: Mapping[tuple[str, str], Mapping[str, Any]],
    nobridge: AlignRows,
    grid: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    """D-IMPL-322's two-map rule, REPORT-ONLY: a question is alignment-SENSITIVE when ANY arm's per-answer unit counts
    (strict sentence line OR cite line, by class) differ between the bridged and the no-bridge map. Counted by the
    question's class (P1 first)."""
    au_n = {
        (str(a["qid"]), str(a["arm"])): answer_units(a, units, fam, flangs, judged, nobridge)
        for a in answers
    }
    sens = sorted(
        {q for (q, a), v in au_bridged.items() if _unit_counts(v) != _unit_counts(au_n[(q, a)])}
    )
    by_class: Counter = Counter()
    for q in sens:
        a0 = next(iter(grid[q].values()))
        by_class[question_class(a0.get("language"), a0.get("pair"))] += 1
    r1n: dict[str, dict[str, dict[str, int]]] = {}
    for arm in sorted({str(a["arm"]) for a in answers}):
        tab: dict[str, Counter] = defaultdict(Counter)
        for (_q, a), v in au_n.items():
            if a == arm:
                for _k, scls, ev in v["units"]:
                    tab[ev][scls] += 1
        r1n[arm] = {ev: dict(tab[ev]) for ev in CLASS_ORDER if ev in tab}
    return {
        "sensitive_questions_by_class": {c: by_class[c] for c in CLASS_ORDER if by_class.get(c)},
        "sensitive_qids": sens,
        "nobridge_R1_useful_units_by_class": r1n,
    }


# ------------------------------------------------------------------------------------------------------ the U2 kit


U2_SEED = "s115-kg-u2"  # v2: a new seed, so no v2 item id can ever join a v1 (s114) label
U2_SHARDS = 3
U2_CANARIES_PER_QUESTION = 2
U2_REPEATS_PER_SHARD = 12
U2_CANARY_VOID_RATE = (
    0.10  # FROZEN before any label: a shard whose canary miss rate EXCEEDS it is voided
)
U2_LABELS = ("full", "partial", "none")
U2_USEFUL = ("full", "partial")
NEED_FIELDS = ("subject_gloss", "property_asked", "answer_type", "answer_quote")
U2_EV_ORDER = (*CLASS_ORDER, "page", "mixed-evidence", "unresolved")


def _h(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def seed_family_keys(
    answers: Iterable[Mapping[str, Any]],
    needs: Mapping[str, Mapping[str, Any]],
    path_to_sha: Mapping[str, str],
    family_of: Mapping[str, str],
) -> dict[str, str]:
    """qid -> the family key of its NEED's seed document: need ``doc`` (a path) -> manifest sha256 -> family (``fam:``),
    else the document itself (``doc:``). Refuses a question with no usable need or a seed path absent from the manifest
    (the s114 kit looked the PATH up in the sha-keyed map, which never hits)."""
    out: dict[str, str] = {}
    for a in answers:
        q = str(a["qid"])
        n = needs.get(str(a.get("need_id")))
        if n is None or n.get("refused") or not n.get("doc"):
            raise ValueError(f"U2: question {q} has no usable need record")
        sha = path_to_sha.get(str(n["doc"]))
        if sha is None:
            raise ValueError(f"U2: the seed document of question {q} is not in the manifest")
        out[q] = f"fam:{family_of[sha]}" if sha in family_of else f"doc:{sha}"
    return out


def _need_view(n: Mapping[str, Any] | None) -> dict[str, Any]:
    return {k: n[k] for k in NEED_FIELDS if n and n.get(k) is not None}


def u2_kit_v2(
    answers: list[dict[str, Any]],
    needs: Mapping[str, Mapping[str, Any]],
    seed_keys: Mapping[str, str],
    *,
    seed: str = U2_SEED,
    n_shards: int = U2_SHARDS,
    canaries_per_question: int = U2_CANARIES_PER_QUESTION,
    repeats_per_shard: int = U2_REPEATS_PER_SHARD,
) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """(shards, key). Every CITED sentence of every answer is one item, deduped per (question, byte-identical text) —
    a labelling-cost dedupe, never a criterion (OI-487). Items carry ONLY item_id / qid / need (the text fields) /
    sentence; no id hashes the arm, so renaming arms leaves the shards identical (blind to arm). A question's items
    live in ONE shard (greedy balance by item count over a seeded order). CANARIES (expect "none"): a sentence of a
    question with a DIFFERENT need, a DIFFERENT seed-family key and in a DIFFERENT shard. REPEATS: items re-issued
    under a new id in the same shard (labeller consistency). Each shard is shuffled."""
    need_of = {str(a["qid"]): str(a.get("need_id")) for a in answers}
    items: dict[str, dict[str, Any]] = {}
    item_q: dict[str, str] = {}
    key: list[dict[str, Any]] = []
    for a in answers:
        q = str(a["qid"])
        for s in sentence_rows(a):
            if s["class"] == "uncited":
                continue
            iid = _h(seed, "item", q, s["text"])
            if iid not in items:
                items[iid] = {
                    "item_id": iid,
                    "qid": q,
                    "need": _need_view(needs.get(need_of[q])),
                    "sentence": s["text"],
                }
                item_q[iid] = q
            key.append({"item_id": iid, "qid": q, "arm": a["arm"], "i": s["i"], "canary": False})
    qids = sorted({str(a["qid"]) for a in answers})
    random.Random(_h(seed, "order")).shuffle(qids)
    n_items = Counter(item_q.values())
    n_sh = max(1, min(n_shards, len(qids)))
    load = [0] * n_sh
    shard_of_q: dict[str, int] = {}
    for q in sorted(qids, key=lambda x: -n_items[x]):  # stable: ties keep the seeded order
        k = min(range(n_sh), key=lambda j: (load[j], j))
        shard_of_q[q] = k
        load[k] += n_items[q]
    shards: list[list[dict[str, Any]]] = [[] for _ in range(n_sh)]
    for iid in sorted(items):
        shards[shard_of_q[item_q[iid]]].append(items[iid])
    for k in key:
        k["shard"] = shard_of_q[k["qid"]] + 1
    for q in sorted(qids):
        own = {items[i]["sentence"] for i in items if item_q[i] == q}
        donors = sorted(
            i
            for i in items
            if need_of[item_q[i]] != need_of[q]
            and seed_keys[item_q[i]] != seed_keys[q]
            and shard_of_q[item_q[i]] != shard_of_q[q]
            and items[i]["sentence"] not in own
        )
        r = random.Random(_h(seed, "canary", q))
        for d in r.sample(donors, min(canaries_per_question, len(donors))):
            cid = _h(seed, "canary", q, d)
            shards[shard_of_q[q]].append(
                {
                    "item_id": cid,
                    "qid": q,
                    "need": _need_view(needs.get(need_of[q])),
                    "sentence": items[d]["sentence"],
                }
            )
            key.append(
                {
                    "item_id": cid,
                    "qid": q,
                    "arm": None,
                    "i": None,
                    "canary": True,
                    "donor_qid": item_q[d],
                    "expect": "none",
                    "shard": shard_of_q[q] + 1,
                }
            )
    for n, sh in enumerate(shards):
        real = sorted(i["item_id"] for i in sh if i["item_id"] in items)
        r = random.Random(_h(seed, "repeat", n))
        for orig in r.sample(real, min(repeats_per_shard, len(real))):
            rid = _h(seed, "repeat", orig)
            sh.append({**items[orig], "item_id": rid})
            key.append(
                {
                    "item_id": rid,
                    "qid": item_q[orig],
                    "arm": None,
                    "i": None,
                    "canary": False,
                    "repeat_of": orig,
                    "shard": n + 1,
                }
            )
        sh.sort(key=lambda i: i["item_id"])
        random.Random(_h(seed, "shuffle", n)).shuffle(sh)
    return shards, key


def u2_shard_counts(
    shards: list[list[dict[str, Any]]], key: list[dict[str, Any]]
) -> dict[int, dict[str, int]]:
    out = {}
    for n, sh in enumerate(shards, 1):
        ks = [k for k in key if k["shard"] == n]
        out[n] = {
            "items": len(sh),
            "canaries": sum(1 for k in ks if k["canary"]),
            "repeats": sum(1 for k in ks if k.get("repeat_of")),
            "questions": len({k["qid"] for k in ks if not k["canary"] and not k.get("repeat_of")}),
        }
    return out


def sentence_evidence(
    answer: Mapping[str, Any],
    s: Mapping[str, Any],
    family_of: Mapping[str, str] | None = None,
    family_langs: Mapping[str, set[str]] | None = None,
    units: Mapping[str, list] | None = None,
) -> str:
    """A cited sentence's evidence line: page cites read "page" (fold 5, outside P1-P3); chunk cites read the question
    language x the cited DOCUMENT language (the English-sibling line through the family join); more than one line ->
    "mixed-evidence"."""
    chunks = answer.get("chunks") or {}
    evs = set()
    for c in s["cites"]:
        if c["kind"] == "page":
            evs.add("page")
        elif c["kind"] == "chunk":
            meta = chunks.get(c["ref_id"]) or {}
            ev = evidence_class(answer.get("language"), meta.get("doc_language"))
            sha = str(meta.get("sha256"))
            fam = (family_of or {}).get(sha, f"doc:{sha}")
            if ev == "P1" and english_sibling(
                str(answer["qid"]), fam, family_langs or {}, units or {}
            ):
                ev = "P1 (English sibling exists)"
            evs.add(ev)
    if not evs:
        return "unresolved"
    return next(iter(evs)) if len(evs) == 1 else "mixed-evidence"


def u2_read(
    answers: list[dict[str, Any]],
    key: list[dict[str, Any]],
    labels: Mapping[str, str],
    *,
    canary_void_rate: float = U2_CANARY_VOID_RATE,
    family_of: Mapping[str, str] | None = None,
    family_langs: Mapping[str, set[str]] | None = None,
    units: Mapping[str, list] | None = None,
) -> dict[str, Any]:
    """REPORT-ONLY U2 reading. Per shard: canaries (a "full"/"partial" canary is a MISS; miss rate over the labelled
    canaries; a rate above ``canary_void_rate``, or no labelled canary, VOIDS the shard) and repeat agreement. Per arm
    (non-voided shards only): labels by evidence line x sentence class. Movable-question useful-sentence counts per
    contrast (the same movable sets as U1) and the ULG vs ULG2 null; the exclusive (kw / kg / kw+kg) useful lines."""
    known = {k["item_id"] for k in key}
    bad = sorted(set(labels) - known)
    if bad:
        raise ValueError(f"U2 labels: {len(bad)} unknown item id(s)")
    for iid, lab in labels.items():
        if lab not in U2_LABELS:
            raise ValueError(f"U2 labels: item {iid} carries a label outside {U2_LABELS}")
    shards: dict[int, dict[str, Any]] = {}
    for n in sorted({int(k["shard"]) for k in key}):
        ks = [k for k in key if k["shard"] == n]
        can = [labels.get(k["item_id"]) for k in ks if k["canary"]]
        miss = sum(1 for x in can if x in U2_USEFUL)
        lab_c = sum(1 for x in can if x is not None)
        rate = (miss / lab_c) if lab_c else None
        rep_pairs = [
            (labels.get(k["item_id"]), labels.get(k["repeat_of"])) for k in ks if k.get("repeat_of")
        ]
        both = [(x, y) for x, y in rep_pairs if x is not None and y is not None]
        voided = rate is None or rate > canary_void_rate
        shards[n] = {
            "canaries": len(can),
            "canary_none": sum(1 for x in can if x == "none"),
            "canary_missed": miss,
            "canary_unlabelled": len(can) - lab_c,
            "canary_miss_rate": rate,
            "voided": voided,
            "void_reason": (
                "no labelled canary"
                if rate is None
                else ("canary miss rate above the frozen rate" if voided else None)
            ),
            "repeats": len(rep_pairs),
            "repeat_agree": sum(1 for x, y in both if x == y),
            "repeat_disagree": sum(1 for x, y in both if x != y),
            "repeat_unlabelled": len(rep_pairs) - len(both),
        }
    live = {n for n, v in shards.items() if not v["voided"]}
    ans = {(str(a["qid"]), str(a["arm"])): a for a in answers}
    srows = {k: {s["i"]: s for s in sentence_rows(a)} for k, a in ans.items()}
    tab: dict[str, dict[str, dict[str, Counter]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(Counter))
    )
    useful: Counter = Counter()  # (qid, arm) -> useful sentences
    exclusive: dict[str, Counter] = defaultdict(Counter)
    for k in key:
        if k["canary"] or k.get("repeat_of") or int(k["shard"]) not in live:
            continue
        q, arm = str(k["qid"]), str(k["arm"])
        s = srows[(q, arm)][k["i"]]
        ev = sentence_evidence(ans[(q, arm)], s, family_of, family_langs, units)
        lab = labels.get(k["item_id"], "unlabelled")
        tab[arm][ev][s["class"]][lab] += 1
        if lab in U2_USEFUL:
            useful[(q, arm)] += 1
            if s["class"] in ("kw", "kg", "kw+kg"):
                exclusive[arm][s["class"]] += 1
    by_arm = {
        arm: {
            ev: {sc: dict(c) for sc, c in sorted(tab[arm][ev].items())}
            for ev in U2_EV_ORDER
            if ev in tab[arm]
        }
        for arm in sorted(tab)
    }
    grid = by_qid_arm(answers)
    live_q = {str(k["qid"]) for k in key if not k["canary"] and int(k["shard"]) in live}
    movable_rows: dict[str, Any] = {}
    for a, b in CONTRASTS:
        rows = []
        for q in movable(grid, a, b):
            if q not in live_q:
                continue
            qa = grid[q][a]
            rows.append(
                {
                    "qid": q,
                    "class": question_class(qa.get("language"), qa.get("pair")),
                    a: useful[(q, a)],
                    b: useful[(q, b)],
                }
            )
        movable_rows[f"{a}_vs_{b}"] = {"movable_n_live": len(rows), "rows": rows}
    null_q = [
        q
        for q, arms in grid.items()
        if q in live_q
        and "ULG" in arms
        and "ULG2" in arms
        and q not in set(movable(grid, "ULG", "UL")) | set(movable(grid, "ULG", "UG"))
    ]
    return {
        "canary_void_rate": canary_void_rate,
        "shards": shards,
        "by_arm": by_arm,
        "U2_R2_movable_useful_sentences": movable_rows,
        "U2_R2_null_ULG_vs_ULG2": {
            "questions": len(null_q),
            "useful_count_differs": sum(
                1 for q in null_q if useful[(q, "ULG")] != useful[(q, "ULG2")]
            ),
        },
        "U2_R3_exclusive_useful_sentences": {
            arm: {c: exclusive[arm].get(c, 0) for c in ("kw", "kg", "kw+kg")}
            for arm in ("ULG", "URG", "ULR", "ULN", "UL", "UG")
        },
    }


# ------------------------------------------------------------------------------------------------------------- CLI


def _read_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _jsonl_out(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="kg_useful_read")
    p.add_argument("--answers", required=True, type=Path)
    p.add_argument("--gold", nargs="*", type=Path, default=[])
    p.add_argument(
        "--judged", nargs="*", type=Path, default=[], help="merged labelling pools (the JUDGED set)"
    )
    p.add_argument(
        "--family-map", type=Path, default=None, help="L-TX map: JSON {sha256: family_id} or rows"
    )
    p.add_argument(
        "--family-meta",
        type=Path,
        default=None,
        help="the family map's meta (documents[sha].family/language): the family-langs join",
    )
    p.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    p.add_argument(
        "--alignment-map",
        nargs="*",
        type=Path,
        default=[],
        help="bridged per-passage map(s), concatenated",
    )
    p.add_argument(
        "--alignment-map-nobridge",
        nargs="*",
        type=Path,
        default=[],
        help="the no-bridge map(s): the two-map rule",
    )
    p.add_argument("--needs", nargs="*", type=Path, default=[])
    p.add_argument(
        "--u2-out",
        type=Path,
        default=None,
        help="write the U2 kit v2 (shards + key) under a local-only/ dir",
    )
    p.add_argument(
        "--u2-key", type=Path, default=None, help="the U2 key (u2-key.jsonl) for --u2-labels"
    )
    p.add_argument(
        "--u2-labels",
        nargs="*",
        type=Path,
        default=[],
        help="labeller outputs: JSONL {item_id, label}",
    )
    args = p.parse_args(argv)
    for flag, val in (("--u2-out", args.u2_out), ("--u2-key", args.u2_key)):
        if val is not None and "local-only" not in val.parts:
            print(
                f"refusing: {flag} carries corpus-derived text; use a local-only/ directory",
                file=sys.stderr,
            )
            return 4
    answers = _read_jsonl(args.answers)
    units = load_units(args.gold)
    judged: set[tuple[str, str]] | None = None
    if args.judged:
        judged = set()
        for jp in args.judged:
            for r in _read_jsonl(jp):
                for q in r.get("member_qids") or [r["qid"]]:
                    judged.update((str(q), str(c["chunk_id"])) for c in r["candidates"])
    fam: dict[str, str] = {}
    if args.family_map is not None:
        raw = json.loads(args.family_map.read_text(encoding="utf-8"))
        fam = {
            str(k): str(v)
            for k, v in (
                raw.items()
                if isinstance(raw, dict)
                else ((r["sha256"], r["family_id"]) for r in raw)
            )
        }
    manifest_files = json.loads(args.manifest.read_text(encoding="utf-8")).get("files") or []
    path_to_sha = {str(f["path"]): str(f["sha256"]) for f in manifest_files if f.get("path")}
    flangs: dict[str, set[str]] = {}
    inputs: dict[str, Any] = {"answers": _sha(args.answers)}
    crosscheck = None
    if args.family_meta is not None:
        meta = json.loads(args.family_meta.read_text(encoding="utf-8"))
        mfam, flangs = family_langs_from_meta(meta)
        if fam and mfam != fam:
            print("refusing: --family-meta documents disagree with --family-map", file=sys.stderr)
            return 5
        fam = fam or mfam
        man_lang = {str(f["sha256"]): f.get("language") for f in manifest_files if f.get("sha256")}
        ans_lang: dict[str, str | None] = {}
        for a in answers:
            for c in (a.get("chunks") or {}).values():
                ans_lang[str(c.get("sha256"))] = c.get("doc_language")
        crosscheck = family_lang_crosscheck(meta, man_lang, ans_lang)
        inputs["family_meta"] = _sha(args.family_meta)
    if args.family_map is not None:
        inputs["family_map"] = _sha(args.family_map)
    align_rows = align_nb = None
    align_recs: list[dict[str, Any]] = []
    try:
        if args.alignment_map:
            align_rows, recs = load_alignment_maps(args.alignment_map)
            align_recs += [{**r, "mode": "bridged"} for r in recs]
        if args.alignment_map_nobridge:
            align_nb, recs = load_alignment_maps(args.alignment_map_nobridge)
            align_recs += [{**r, "mode": "nobridge"} for r in recs]
        rep = build_report(
            answers,
            units,
            fam,
            flangs,
            judged=judged,
            align_rows=align_rows,
            align_rows_nobridge=align_nb,
        )
    except (fl.FlipRefused, ValueError) as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 6
    pairs = rep.pop("topup_unscored_pairs")
    rep["inputs_sha256"] = {
        **inputs,
        "gold": [_sha(x) for x in args.gold],
        "judged": [_sha(x) for x in args.judged],
        "needs": [_sha(x) for x in args.needs],
    }
    rep["alignment_maps"] = align_recs
    rep["family_langs_source"] = (
        "family meta documents[sha].language" if flangs else "label fallback only"
    )
    if crosscheck is not None:
        rep["family_langs_crosscheck"] = crosscheck
    rep["judged_set"] = (
        "merged labelling pools"
        if judged is not None
        else "none (every labelled cite counts as judged)"
    )
    needs: dict[str, Any] = {}
    for npth in args.needs:
        for r in _read_jsonl(npth):
            needs[str(r["need_id"])] = r
    rep["canary_rule"] = (
        "different need_id AND different seed-family key (need doc path -> manifest sha256 -> family map, else the "
        "document) AND a different shard"
    )
    if args.u2_out is not None:
        try:
            keys = seed_family_keys(answers, needs, path_to_sha, fam)
        except ValueError as exc:
            print(f"refusing: {exc}", file=sys.stderr)
            return 6
        shards, key = u2_kit_v2(answers, needs, keys)
        args.u2_out.mkdir(parents=True, exist_ok=True)
        for n, sh in enumerate(shards, 1):
            _jsonl_out(args.u2_out / f"shard-{n}.jsonl", sh)
        _jsonl_out(args.u2_out / "u2-key.jsonl", key)
        _jsonl_out(
            args.u2_out / "u1-topup-requests.jsonl", ({"qid": q, "chunk_id": c} for q, c in pairs)
        )
        rep["u2_kit"] = {
            "seed": U2_SEED,
            "per_shard": u2_shard_counts(shards, key),
            "items_total": sum(len(sh) for sh in shards),
            "keyed": len(key),
            "seed_family_keys": dict(Counter(k.split(":", 1)[0] for k in keys.values())),
            "files_sha256": {
                f.name: _sha(f) for f in sorted(args.u2_out.iterdir()) if f.suffix == ".jsonl"
            },
        }
    if args.u2_labels:
        if args.u2_key is None:
            print("refusing: --u2-labels needs --u2-key", file=sys.stderr)
            return 4
        key = _read_jsonl(args.u2_key)
        labels: dict[str, str] = {}
        for lp in args.u2_labels:
            for r in _read_jsonl(lp):
                if str(r["item_id"]) in labels:
                    print(f"refusing: item {r['item_id']} labelled twice", file=sys.stderr)
                    return 6
                labels[str(r["item_id"])] = str(r["label"])
        try:
            rep["U2"] = u2_read(
                answers, key, labels, family_of=fam, family_langs=flangs, units=units
            )
        except ValueError as exc:
            print(f"refusing: {exc}", file=sys.stderr)
            return 6
        rep["inputs_sha256"]["u2_key"] = _sha(args.u2_key)
        rep["inputs_sha256"]["u2_labels"] = [_sha(x) for x in args.u2_labels]
    json.dump(rep, sys.stdout, indent=1, sort_keys=True, default=str)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
