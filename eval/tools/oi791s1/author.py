"""The S1 AUTHORING kits and the PACK FREEZE (card section 2; stage 2).

DOC   document-seeded questions. Seeds by the A1 kit's stratum R (eval/tools/claimvalue/draw.py), its own statements
      and functions imported, on a READ-ONLY session, bucket "main", in the kit's hash order. What the card registers
      and the A1 kit's defaults do not give, so it is set here:
        the family floor is THREE (the card, and the authoring rubric's own floor); A1's main pack used four;
        every question is written in ENGLISH whatever the seed's languages; A1 wrote Russian questions for Russian
        seeds and its top-up kit dropped every non-English seed;
        no claim-store read (A1's draw also read cells, tensions and pages for its stratum C).
      r4 (D-998 option A): `doc-seeds` draws through seedq.draw, which filters every passage (floor, reference list,
      navigation, sign-up, repeated lines, duplicates in the seed and across the draw) BEFORE the seed is assembled;
      ``doc_draw`` below is r3's draw, kept as the reproduction baseline (probe M22).
      The author prompt is A1's own (a1mn_kit.author_prompt, loaded from its tracked path) with its first line naming
      this round, its four-family paragraph replaced by the rubric's floor and "4-8 facts" read "3-8 facts"; a moved
      line refuses. Acceptance: claimvalue.mainpack.resolve_question (every quote located and verified exactly against
      the canonical text), an English question, and facts from three or more families.
      THE QUOTE LOCATOR is forked here, not edited there (C1). claimvalue's locator finds a quote exactly or with its
      whitespace runs loosened; a quote whose author dropped an invisible FORMAT codepoint (U+200C, ordinary in Farsi
      spelling) or typed a space for it is not found, and one such quote refuses the whole question: Farsi-bearing
      seeds would be refused more often than others, unseen. `locate_quote_cf` tries claimvalue's locator first and
      then lets format codepoints of the PASSAGE fall between any two characters of the quote and stand where the
      quote has a space or a format codepoint. It returns offsets into the passage, so the stored span is the exact
      passage slice and is still verified character for character against the canonical text. Every acceptance
      prints its refusals by class and by the languages of the seed's passages, and the accepted share by language
      against the seeds read, so a language skew is seen before the pack is frozen.
SUBJ  subject-seeded questions: the round-12 kit unchanged (scripts/d3/r12_kit.py `seeds` on a new run root; r12_lib's
      render, packer, rubric and validator, imported). S1 takes its P1 English-question seeds, those of three or more
      works first, in the kit's own order. The prompt is the kit's with its first line naming this round.
NC    the six likely-not-covered questions are given, not authored.

SEED ORDER IS THE PACK ORDER. Seeds are authored in the pinned order; the planned pack is the first 130 (DOC) and 40
(SUBJ) accepted questions in that order and each block is the next 120 and 40, so both blocks are fixed before anyone
sees a label."""

from __future__ import annotations

import contextlib
import json
import math
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import pins, stagekit
from .pins import Refused

A1_KIT = "eval/reports/session-136/a1main/kit/a1mn_kit.py"
MIN_FAMILIES = 3  # the card's and the rubric's floor
ACCEPT = 0.75  # the planning acceptance (cost.py ACCEPT)
DOC_LANE_MAX = 18  # seeds per author lane (the A1 kit's lane size)
CANARY_SEEDS = 6  # the author canary: the first 6 seeds of each style, staged as their own wave
A1_FIRST = "You are one stateless question AUTHOR (lane {i} of {n}) for the OI-537 claim-value reading. Report-only."
A1_FLOOR_START = "THIS PACK'S EVIDENCE FLOOR:"
A1_FLOOR_END = "For EACH seed write exactly one output object"
A1_FACTS = "(one question + 4-8 facts, or a"
R12_FIRST = "ROUND 12 (pack "


#: every BMP codepoint of Unicode general category Cf (format), as a regex class body (tested against unicodedata)
CF = "\u00ad\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb"
_CF_ONE = re.compile(f"[{CF}]")


def locate_quote_cf(passage: str, quote: str) -> tuple[int, int, bool] | None:
    """claimvalue.mainpack.locate_quote, then ONE further path: format codepoints of the passage may fall between
    any two characters of the quote, and a run of whitespace or format codepoints in the quote matches a non-empty
    run of either in the passage. Every other codepoint matches only itself. Offsets are into ``passage``."""
    from claimvalue import mainpack as mp

    loc = _MP_LOCATE(passage, quote) if _MP_LOCATE is not None else mp.locate_quote(passage, quote)
    if loc is not None or not quote:
        return loc
    parts: list[str] = []
    gap = False
    for ch in quote.strip():
        if ch.isspace() or _CF_ONE.match(ch):
            gap = True
            continue
        if parts:
            parts.append(f"[\\s{CF}]+" if gap else f"[{CF}]*")
        parts.append(re.escape(ch))
        gap = False
    if not parts:
        return None
    m = re.search("".join(parts), passage)
    return (m.start(), m.end(), True) if m else None


_MP_LOCATE: Any = None


def a1() -> Any:
    pins.pinned("eval/reports/session-136/a1refresh/kit/a1rf_kit.py")
    return pins.load(A1_KIT, "a1mn_kit")


def r12() -> tuple[Any, Any]:
    import sys

    d = str(pins.REPO / "scripts" / "d3")
    if d not in sys.path:
        sys.path.insert(0, d)
    lib = pins.load("scripts/d3/r12_lib.py", "r12_lib")
    pins.pinned("scripts/fa/gold/round_audit.py")
    return lib, pins.load("scripts/d3/r12_kit.py", "r12_kit")


# ---------------------------------------------------------------------------------------------------- DOC seeds
def doc_draw(
    conn: Any, n_seeds: int, family_of: Callable[[str], str], expect_db: str
) -> dict[str, Any]:
    """Stratum R seeds in the kit's hash order (bucket main, three or more families). READ ONLY: one hash-ordered
    scan of km.chunks with a LIMIT (no vector read), one ANN read of 30 neighbours a candidate, one chunk read a seed
    (MIG.06); 60 s statement timeout."""
    from claimvalue import draw as D
    from d3cap.common import assert_read_only
    from sqlalchemy import text

    assert_read_only(conn, expect_db)
    conn.execute(text("SET LOCAL statement_timeout = '60s'"))
    conn.execute(text("SET LOCAL hnsw.ef_search = 120"))
    seeds: list[dict[str, Any]] = []
    tried = 0
    cands = conn.execute(
        text(D._R_CAND_SQL), {"salt": D.SALT, "lim": D.r_candidate_limit(n_seeds)}
    ).all()
    for cid, sha in cands:
        key = f"R|{cid}"
        if D.bucket(key) not in D.BUCKETS["main"]:
            continue
        if len(seeds) >= n_seeds:
            break
        tried += 1
        nbs = conn.execute(text(D._R_NB_SQL), {"cid": cid}).all()
        if not D.r_seed_ok(
            sha, [(r[1], float(r[2])) for r in nbs], family_of, min_families=MIN_FAMILIES
        ):
            continue
        ids = [cid, *[r[0] for r in nbs if float(r[2]) >= 0.7]]
        rows = conn.execute(text(D._CHUNKS_SQL), {"ids": ids}).all()
        seeds.append(
            {
                "seed_key": key,
                "stratum": "R",
                "passages": D.pick_passages([tuple(r) for r in rows], family_of, key),
            }
        )
    conn.rollback()
    return {"seeds": seeds, "tried": tried, "candidates": len(cands)}


def doc_draw_manifest(
    seeds: Sequence[Mapping[str, Any]], passages_sha: str, extra: Mapping[str, Any]
) -> dict:
    from claimvalue import draw as D

    return D.manifest(
        "main",
        [s["seed_key"] for s in seeds],
        {
            "min_families": MIN_FAMILIES,
            "passages_sha256": passages_sha,
            "by_stratum": {"R": len(seeds)},
            **extra,
        },
    )


def doc_units(seeds: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The author's units and the registry behind them (a1mn_kit.cmd_authorkit's shapes; question language English)."""
    from claimvalue import mainpack as mp

    units: list[dict[str, Any]] = []
    registry: dict[str, Any] = {}
    for s in seeds:
        sid = mp.seed_id(s["seed_key"])
        if sid in registry:
            raise Refused("seed id collision")
        registry[sid] = {
            "seed_key": s["seed_key"],
            "stratum": s["stratum"],
            "question_language": "en",
            "passages": {
                p["passage_id"]: {
                    k: p[k] for k in ("chunk_id", "doc_sha256", "char_start", "family", "language")
                }
                for p in s["passages"]
            },
        }
        units.append(
            {
                "seed_id": sid,
                "question_language": "en",
                "passages": [
                    {k: p[k] for k in ("passage_id", "family", "language", "title", "text")}
                    for p in s["passages"]
                ],
            }
        )
    return units, registry


def doc_prompt(i: int, n: int, seeds: int, rubric: Path, inp: Path, out: Path) -> str:
    """A1's prompt file with three registered patches; anything that moved refuses."""
    base = a1().author_prompt(i, n, seeds, rubric, pins.PINS[pins.RUBRIC_DOC], inp, out)
    head, rest = base.split("\n", 1)
    if head != A1_FIRST.format(i=i, n=n):
        raise Refused("a1mn_kit.author_prompt's first line moved: re-review the S1 header patch")
    a, b = rest.find(A1_FLOOR_START), rest.find(A1_FLOOR_END)
    if a < 0 or b < a or rest.count(A1_FACTS) != 1:
        raise Refused(
            "a1mn_kit.author_prompt's floor paragraph moved: re-review the S1 floor patch"
        )
    floor = (
        "THIS PACK'S EVIDENCE FLOOR: the rubric's own. The question's COMPLETE answer must need facts from AT LEAST\n"
        "THREE different families (passages of ONE family count as one family). Write the question in ENGLISH\n"
        "whatever the languages of the passages (each seed's question_language says so); quotes stay in the\n"
        "passage's own language, copied verbatim.\n"
    )
    rest = (rest[:a] + floor + rest[b:]).replace(A1_FACTS, "(one question + 3-8 facts, or a")
    return (
        f"You are one stateless question AUTHOR (lane {i} of {n}) for the S1 passage read of OI-791 (a) "
        "(CARD-OI791A-S1; the OI-537 claim-value authoring rubric, unchanged). Report-only.\n"
        + rest
    )


def _staged_ids(run: Path, kind: str) -> list[str]:
    d = run.resolve() / "local-only" / f"registry-{kind}"
    out: list[str] = []
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        out += json.loads(p.read_text(encoding="utf-8"))["order"]
    return out


def doc_stage(
    run: Path, seeds: Sequence[Mapping[str, Any]], count: int, scope: str, *, canary: bool = False
) -> dict[str, Any]:
    """Stage the next ``count`` unstaged seeds, in the draw's order."""
    from claimvalue import mainpack as mp

    done = set(_staged_ids(run, "doc"))
    todo = [s for s in seeds if mp.seed_id(s["seed_key"]) not in done][:count]
    if not todo:
        raise Refused("no unstaged DOC seed is left in the draw")
    units, registry = doc_units(todo)
    lanes = mp.split_lanes(units, DOC_LANE_MAX)
    wave = f"doc-{len(list((run.resolve() / 'stage').glob('doc-*.json'))) + 1:02d}"
    shards, index = [], {}
    for i, lane in enumerate(lanes, 1):
        sid = f"{wave}-{i:02d}"
        index[sid] = i
        shards.append({"shard_id": sid, "render": pins.dump_jsonl(lane), "records": len(lane)})

    def prompt_of(sid: str, n: int, rubric: Path, render_p: Path, out_p: Path) -> str:
        return doc_prompt(index[sid], len(lanes), n, rubric, render_p, out_p)

    rec = stagekit.stage(
        run,
        wave,
        "doc-author",
        scope,
        shards,
        prompt_of,
        pins.RUBRIC_DOC,
        extra={"seeds": len(todo), "canary": canary},
    )
    pins.excl_write(
        pins.local_only(run.resolve() / "local-only" / "registry-doc" / f"{wave}.json"),
        json.dumps(
            {
                "wave": wave,
                "order": [u["seed_id"] for u in units],
                "registry": registry,
                "lanes": {
                    f"{wave}-{i:02d}": [u["seed_id"] for u in lane]
                    for i, lane in enumerate(lanes, 1)
                },
                "passage_text": {
                    u["seed_id"]: {p["passage_id"]: p["text"] for p in u["passages"]} for u in units
                },
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
    )
    return rec


@contextlib.contextmanager
def cf_locator() -> Iterator[Counter[str]]:
    """claimvalue.mainpack.locate_quote rebound to the fork for the length of an acceptance (the module is not
    edited). Yields the count of quotes only the fork located."""
    from claimvalue import mainpack as mp

    global _MP_LOCATE  # noqa: PLW0603 - claimvalue's own locator, kept while the fork stands in for it
    if _MP_LOCATE is not None:
        raise Refused("the quote locator is already rebound")
    counts: Counter[str] = Counter()
    kept = mp.locate_quote

    def locate(passage: str, quote: str) -> tuple[int, int, bool] | None:
        loc = locate_quote_cf(passage, quote)
        if loc is not None and kept(passage, quote) is None:
            counts["quotes_cf_located"] += 1
        return loc

    _MP_LOCATE = kept
    mp.locate_quote = locate
    try:
        yield counts
    finally:
        mp.locate_quote = kept
        _MP_LOCATE = None


def doc_accept(
    run: Path,
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    *,
    audited: bool = True,
) -> dict[str, Any]:
    """Every staged DOC wave's outputs -> accepted questions in SEED ORDER, refusals by class, and both by the
    languages of the seed's passages (a seed counts once under each language it holds). Counts only."""
    from claimvalue import mainpack as mp

    from . import seedq  # the filler proxy (report-only); imported here: seedq imports this module

    kit = a1()
    run = run.resolve()
    accepted: list[dict[str, Any]] = []
    refusals: Counter[str] = Counter()
    located: Counter[str] = Counter()
    read_lang: Counter[str] = Counter()
    ok_lang: Counter[str] = Counter()
    why_lang: Counter[str] = Counter()
    by_flag: dict[str, Any] = {"flagged": Counter(), "unflagged": Counter(), "refusals": Counter()}
    seeds = pending = 0
    void = stagekit.voided(run)
    n_void = void_seeds = 0
    with cf_locator() as cf:
        for reg_p in sorted((run / "local-only" / "registry-doc").glob("*.json")):
            reg = json.loads(reg_p.read_text(encoding="utf-8"))
            stage = json.loads((run / "stage" / f"{reg['wave']}.json").read_text(encoding="utf-8"))
            outs: dict[str, Any] = {}
            for s in stage["shards"]:
                op = Path(s["output_path"])
                want = reg["lanes"][s["shard_id"]]
                if s["shard_id"] in void:  # voided by a ruling: never read, not pending
                    n_void += 1
                    void_seeds += len(want)
                    continue
                if not op.is_file():
                    pending += 1
                    continue
                if audited:
                    stagekit.require_audit(run, s["shard_id"])
                rows = read_output(op, s["shard_id"])
                got = [str(o.get("seed_id")) for o in rows if isinstance(o, dict)]
                if sorted(got) != sorted(want):
                    raise Refused(
                        f"shard {s['shard_id']}: its outputs do not cover its seeds one to one (re-dispatch the shard)"
                    )
                outs.update({str(o["seed_id"]): o for o in rows if isinstance(o, dict)})
            for sid in reg["order"]:
                if sid not in outs:
                    continue
                seeds += 1
                entry = reg["registry"][sid]
                langs = sorted({str(p["language"]) for p in entry["passages"].values()})
                read_lang.update(langs)
                flag = (
                    "flagged"
                    if seedq.filler_flag(
                        [
                            {"text": reg["passage_text"][sid][pid], "doc_sha256": p["doc_sha256"]}
                            for pid, p in entry["passages"].items()
                        ]
                    )
                    else "unflagged"
                )
                by_flag[flag]["read"] += 1
                st: dict[str, int] = {}
                q, why = mp.resolve_question(
                    outs[sid], entry, reg["passage_text"][sid], canon_of, stats=st
                )
                located.update(st)
                if q is not None and (
                    q.language != "en" or not r12()[0].script_ok(q.question, "en")
                ):
                    q, why = None, "s1:question_not_english"
                if q is not None:
                    fams = {family_of(src.doc_sha256) for f in q.facts for src in f.sources}
                    if len(fams) < MIN_FAMILIES:
                        q, why = None, "s1:under_three_families"
                if q is None:
                    refusals[why] += 1
                    why_lang.update(f"{why} | {lang}" for lang in langs)
                    by_flag["refusals"][f"{flag} | {why}"] += 1
                    continue
                ok_lang.update(langs)
                by_flag[flag]["accepted"] += 1
                accepted.append(
                    {
                        "seed_id": sid,
                        "qid": q.qid,
                        "question": q.question,
                        "record": kit.question_record(q),
                        # D-1017: the seed's template-filler flag (seedq.filler_flag) rides into the pack, so the
                        # reading can print its lines without the flagged questions (report-only)
                        "filler": flag == "flagged",
                    }
                )
        located.update(cf)
    return {
        "accepted": accepted,
        "refusals": dict(sorted(refusals.items())),
        "seeds_read": seeds,
        "shards_pending": pending,
        "shards_voided": n_void,
        "seeds_voided": void_seeds,
        "quotes": dict(located),
        "by_language": {
            lang: {"seeds_read": n, "accepted": ok_lang[lang]}
            for lang, n in sorted(read_lang.items())
        },
        "refusals_by_class_and_language": dict(sorted(why_lang.items())),
        "by_filler": {k: dict(v) for k, v in by_flag.items()},
    }


def language_lines(res: Mapping[str, Any]) -> list[str]:
    """The DOC acceptance by the languages of the seeds' passages: where a language is refused more than the rest."""
    by = res["by_language"]
    total_read, total_ok = res["seeds_read"], len(res["accepted"])
    rate = total_ok / total_read if total_read else 0.0
    low = [
        lang
        for lang, v in by.items()
        if v["seeds_read"] >= 10 and v["accepted"] / v["seeds_read"] < rate - 0.15
    ]
    return [
        "S1 DOC-ACCEPT by seed passage language (a seed counts under each language it holds), accepted of read: "
        + (
            " | ".join(f"{lang} {v['accepted']} of {v['seeds_read']}" for lang, v in by.items())
            or "none"
        )
        + f" | all seeds {total_ok} of {total_read}",
        "S1 DOC-ACCEPT refusals by class and seed passage language: "
        + (
            " | ".join(f"{k} {v}" for k, v in res["refusals_by_class_and_language"].items())
            or "none"
        ),
        "S1 DOC-ACCEPT language skew (a language of 10 or more seeds accepted 0.15 or more under the whole): "
        + (", ".join(low) + " -> RELAY before the pack freeze" if low else "none"),
    ]


# --------------------------------------------------------------------------------------------------- SUBJ seeds
def subj_order(seeds: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """S1's seeds of a round-12 export: P1 seeds with an English question, three or more works first, otherwise in
    the kit's own order (a stable sort, the kit's own "broadest first")."""
    lib, _kit = r12()
    mine = [s for s in seeds if s["p_class"] == "P1" and s["q_lang"] == "en"]
    return sorted(mine, key=lambda s: int(s.get("n_works") or 0) < lib.PREFERRED_WORKS)


def subj_prompt(sid: str, n: int, render_p: Path, out_p: Path) -> str:
    lib, _kit = r12()
    base = lib.build_prompt(
        1, "main", n, render_p, out_p, pins.pinned(pins.RUBRIC_SUBJ).read_text(encoding="utf-8")
    )
    head, rest = base.split("\n", 1)
    if not head.startswith(R12_FIRST) or not head.endswith(f"Agent type {lib.AGENT_TYPE}."):
        raise Refused("r12_lib.build_prompt's first line moved: re-review the S1 header patch")
    return (
        f"S1 passage read of OI-791 (a) (CARD-OI791A-S1), subject-seeded questions by the round-12 rules, author shard "
        f"{sid} ({n} seeds). Agent type {pins.AGENTS['subj-author'][0]}.\n" + rest
    )


def subj_stage(
    run: Path, seeds: Sequence[Mapping[str, Any]], count: int, scope: str, *, canary: bool = False
) -> dict[str, Any]:
    """Stage the next ``count`` unstaged seeds of S1's order (`subj_order`)."""
    lib, kit = r12()
    done = set(_staged_ids(run, "subj"))
    todo = [dict(s) for s in subj_order(seeds) if s["seed_id"] not in done][:count]
    if not todo:
        raise Refused("no unstaged SUBJ seed is left in the export")
    wave = f"subj-{len(list((run.resolve() / 'stage').glob('subj-*.json'))) + 1:02d}"
    reserve = len(subj_prompt("subj-00-00", 99, Path("/x" * 60), Path("/y" * 60)).encode()) + 256
    packed = lib.pack(todo, kit.BUDGET_BYTES - reserve, kit.MAX_PER_SHARD)
    shards, lanes = [], {}
    for i, sh in enumerate(packed, 1):
        sid = f"{wave}-{i:02d}"
        lanes[sid] = [s["seed_id"] for s in sh]
        shards.append(
            {"shard_id": sid, "render": "".join(lib.render_seed(s) for s in sh), "records": len(sh)}
        )

    def prompt_of(sid: str, n: int, _rubric: Path, render_p: Path, out_p: Path) -> str:
        return subj_prompt(sid, n, render_p, out_p)

    rec = stagekit.stage(
        run,
        wave,
        "subj-author",
        scope,
        shards,
        prompt_of,
        pins.RUBRIC_SUBJ,
        extra={"seeds": len(todo), "canary": canary},
    )
    pins.excl_write(
        pins.local_only(run.resolve() / "local-only" / "registry-subj" / f"{wave}.json"),
        json.dumps(
            {"wave": wave, "order": [s["seed_id"] for s in todo], "lanes": lanes}, sort_keys=True
        ),
    )
    return rec


def subj_accept(
    run: Path, seeds: Sequence[Mapping[str, Any]], *, audited: bool = True
) -> dict[str, Any]:
    """Every staged SUBJ wave's outputs -> accepted questions in SEED ORDER. The round-12 validator decides: a
    structural problem refuses the shard (re-dispatch), a style problem or a duplicate drops that one record."""
    lib, _kit = r12()
    by_id = {s["seed_id"]: s for s in seeds}
    run = run.resolve()
    accepted: list[dict[str, Any]] = []
    refusals: Counter[str] = Counter()
    drops: Counter[str] = Counter()
    seen: set[str] = set()
    n_seeds = pending = n_void = void_seeds = 0
    void = stagekit.voided(run)
    for reg_p in sorted((run / "local-only" / "registry-subj").glob("*.json")):
        reg = json.loads(reg_p.read_text(encoding="utf-8"))
        stage = json.loads((run / "stage" / f"{reg['wave']}.json").read_text(encoding="utf-8"))
        for s in stage["shards"]:
            op = Path(s["output_path"])
            want = reg["lanes"][s["shard_id"]]
            if s["shard_id"] in void:  # voided by a ruling: never read, not pending
                n_void += 1
                void_seeds += len(want)
                continue
            if not op.is_file():
                pending += 1
                continue
            if audited:
                stagekit.require_audit(run, s["shard_id"])
            recs = read_output(op, s["shard_id"])
            if len(recs) != len(want):
                raise Refused(
                    f"shard {s['shard_id']}: {len(recs)} records for {len(want)} seeds (re-dispatch)"
                )
            for rec, sid in zip(recs, want, strict=True):
                n_seeds += 1
                probs = lib.validate_record(rec, by_id[sid])
                hard = [p for p in probs if not lib.is_style(p)]
                if hard:
                    raise Refused(
                        f"shard {s['shard_id']}: a structural problem ({hard[0]}): re-dispatch the shard"
                    )
                if rec.get("status") == "refusal":
                    refusals[str(rec.get("refusal_class"))] += 1
                    continue
                k = lib.norm_question(rec["question"])
                why = probs or (["duplicate question"] if k in seen else [])
                if why:
                    drops[lib.drop_reason(why[0]) if probs else "duplicate_question"] += 1
                    continue
                seen.add(k)
                accepted.append(
                    {"seed_id": sid, "qid": lib.qid_for(sid), "question": rec["question"]}
                )
    return {
        "accepted": accepted,
        "refusals": dict(sorted(refusals.items())),
        "drops": dict(sorted(drops.items())),
        "seeds_read": n_seeds,
        "shards_pending": pending,
        "shards_voided": n_void,
        "seeds_voided": void_seeds,
    }


def read_output(path: Path, shard_id: str) -> list[Any]:
    try:
        return pins.read_jsonl(path)
    except ValueError as exc:
        raise Refused(
            f"shard {shard_id}: its output does not parse as JSON lines (re-dispatch the shard)"
        ) from exc


def next_count(stratum: str, accepted: int, in_flight: int, with_block: bool = False) -> int:
    """How many more seeds to stage for the target at the planning acceptance."""
    target = (pins.WITH_BLOCK if with_block else pins.PLANNED)[stratum]
    return max(0, math.ceil((target - accepted) / ACCEPT) - in_flight)


# -------------------------------------------------------------------------------------------------- pack freeze
def freeze(
    doc: Sequence[Mapping[str, Any]],
    subj: Sequence[Mapping[str, Any]],
    nc: Sequence[Mapping[str, Any]],
    scope: str,
    planned_manifest: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The pack rows of one scope from the accepted questions in seed order. planned: the first 130 DOC and 40 SUBJ
    plus the six NC; doc-block: DOC 131 to 250; subj-block: SUBJ 41 to 80. Too few accepted questions refuses.
    A block is frozen against the planned pack's manifest: the questions before the block's window must be exactly
    the planned pack's, in order (an acceptance that moved since then would shift the window)."""
    rows: list[dict[str, Any]] = []
    if scope in ("doc-block", "subj-block"):
        if planned_manifest is None:
            raise Refused("a block is frozen against the planned pack's manifest")
        style, src = ("DOC", doc) if scope == "doc-block" else ("SUBJ", subj)
        was = [q["qid"] for q in planned_manifest["questions"] if q["stratum"] == style]
        now = [q["qid"] for q in src[: pins.PLANNED[style]]]
        if was != now:
            raise Refused(
                f"the first {pins.PLANNED[style]} accepted {style} questions are no longer the planned pack's: the "
                "block's window would shift; nothing is frozen"
            )

    def take(stratum: str, src: Sequence[Mapping[str, Any]], lo: int, hi: int) -> None:
        if len(src) < hi:
            raise Refused(
                f"{stratum}: {len(src)} accepted questions, {hi} needed for scope {scope}"
            )
        rows.extend(
            {
                "qid": q["qid"],
                "question": q["question"],
                "language": "en",
                "stratum": stratum,
                "scope": scope,
                "order": i,
                # D-1017: DOC only (the filler proxy is a DOC-seed measure); None where it is not defined
                "filler_flag": bool(q.get("filler")) if stratum == "DOC" else None,
            }
            for i, q in enumerate(src[lo:hi], lo + 1)
        )

    if scope == "planned":
        take("DOC", doc, 0, pins.PLANNED["DOC"])
        take("SUBJ", subj, 0, pins.PLANNED["SUBJ"])
        if len(nc) != pins.N_NC:
            raise Refused(f"{len(nc)} likely-not-covered questions given, {pins.N_NC} registered")
        rows.extend(
            {
                "qid": q["qid"],
                "question": q["question"],
                "language": "en",
                "stratum": "NC",
                "scope": scope,
                "order": i,
                "filler_flag": None,
            }
            for i, q in enumerate(nc, 1)
        )
    elif scope == "doc-block":
        take("DOC", doc, pins.PLANNED["DOC"], pins.WITH_BLOCK["DOC"])
    elif scope == "subj-block":
        take("SUBJ", subj, pins.PLANNED["SUBJ"], pins.WITH_BLOCK["SUBJ"])
    else:
        raise Refused(f"unknown scope {scope!r}")
    if len({r["qid"] for r in rows}) != len(rows):
        raise Refused("a question id occurs twice in the pack")
    return rows


def write_pack(
    run: Path, rows: Sequence[Mapping[str, Any]], scope: str, inputs: Mapping[str, str]
) -> dict[str, Any]:
    run = run.resolve()
    pack_p = pins.local_only(run / "local-only" / f"pack-{scope}.jsonl")
    pins.excl_write(pack_p, pins.dump_jsonl(rows))
    man = {
        "card_sha256": pins.PINS[pins.CARD],
        "kit_sha256": pins.kit_sha(),
        "scope": scope,
        "pack_sha256": pins.sha_file(pack_p),
        "inputs": dict(sorted(inputs.items())),
        "by_stratum": dict(sorted(Counter(r["stratum"] for r in rows).items())),
        "questions": [
            {
                "qid": r["qid"],
                "stratum": r["stratum"],
                "order": r["order"],
                "question_sha256": pins.sha_bytes(str(r["question"]).encode("utf-8")),
                "filler_flag": r.get("filler_flag"),
            }
            for r in rows
        ],
    }
    man_p = run / f"pack-manifest-{scope}.json"
    pins.excl_write(man_p, json.dumps(man, sort_keys=True, indent=1) + "\n")
    return {
        "pack": str(pack_p),
        "manifest": str(man_p),
        "manifest_sha256": pins.sha_file(man_p),
        **man["by_stratum"],
    }
