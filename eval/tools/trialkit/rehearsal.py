"""THE REHEARSAL (card 2.9): zero model cost, before the window. A HYBRID, declared as one.

THE 30 ITEMS, by rule (card r1 2.9, X-13; review r1 L-6; build_fixture): the S1 document-seeded pack in its own pack
order; an item is taken when its seed document's language (the draw's frozen languages, D-1966) is in CELLS, its seed
document is not a row left out of the seed frame, it holds 4 or more facts with first-class-language evidence, and its
real fields pass Q2 and Q4-Q8 as written (skips counted by rule), until every fixture cell is full (the draw's quotas;
the class label alternates entity / broad); a cell the pack cannot fill takes the next eligible item of another cell
(counted; its label a fixture field). Each item goes through the kit's OWN acceptance on real fields (every quote
re-keyed to raw sha256 plus the exact slice of the KEPT canon, its seed passage as the passage reference; 2.6's entry
and fact removal; the CORE marks by the acceptance rule, 2.6) before the audit.

RUN ON REAL FIELDS: Q2, Q4, Q5 (the K0 clone and the kept manifest), Q6, Q7, Q8, Q12 (the list writer), Q9's file
count (the real sweep over the whole manifest for the fixture terms). RUN ON FIXTURE FIELDS, said on the output's
face: Q1 (class labels and cells), Q3 (the fixture manifest is the items' own seed keys in pack order), Q9's SECOND
dispositions, Q10 (three fixture seat records), Q11 (the real draw tool's statement list; a FIXTURE excluded-pack list
of the S1 pack's other items; the planted-row clause on the real manifest).

KNOWN-BAD (KNOWN_BAD): one damaged copy or input for EVERY rule Q1-Q12, fourteen in all (Q5 and Q11 two each; the
wrong store identity and an advisor call read NO READING), each refused on its own rule; the damage to a quote, a key
and a sha256 is made on REAL fields. C1: the pack re-serialised (record order, key order, whitespace) reads the same
verdict and canonical sha256; real quotes damaged only in whitespace runs or format codepoints are located to the exact
slice, and the same damage on a wrong quote is refused. THE STAGING EXERCISE: the three seats' staging, acceptance and
transcript audit on stub outputs and stand-in transcripts in a scratch root (one stand-in carries an advisor call: its
audit must read unclean)."""

from __future__ import annotations

import copy
import json
import random
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import accept as A
from . import audit as AU
from . import const as C
from . import pack as P
from . import stage as S
from . import sweep as W
from .util import Refused, dump_jsonl, local_only, read_jsonl, sha_text

ZWNJ = "\u200c"


# ------------------------------------------------------------------------------------------------ the S1 inputs
def s1_inputs(run: Path) -> dict[str, Any]:
    """The S1 pack rows (DOC, pack order), the accepted records by qid, the registry entries and passage texts."""
    from .draw import s1_exclusions  # the pins are checked there

    s1_exclusions(run)
    pack = [
        r
        for r in read_jsonl(run / "local-only" / "pack-planned.jsonl")
        if r.get("stratum") == "DOC"
    ]
    acc = {str(r["qid"]): r for r in read_jsonl(run / "local-only" / "doc-accepted-planned.jsonl")}
    reg: dict[str, Any] = {}
    text: dict[str, Any] = {}
    for p in sorted((run / "local-only" / "registry-doc").glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        reg.update(d["registry"])
        text.update(d["passage_text"])
    return {"pack": pack, "accepted": acc, "registry": reg, "passage_text": text}


def fixture_term(quote: str) -> str | None:
    """The fixture's sweep term (a rule on real text, no choice): the longest normalised word of the quote (ties: the
    first); a Han run is cut to its first three characters."""
    from .util import is_han

    words = re.findall(r"\w+", A.normalise(quote))
    words = [w for w in words if len(w) >= (2 if is_han(w) else 4) and not w.isdigit()]
    if not words:
        return None
    w = max(words, key=len)
    return w[:3] if is_han(w) else w


def _passage_of(
    reg: Mapping[str, Any], texts: Mapping[str, str], sha: str, a: int, b: int
) -> dict[str, Any] | None:
    for pid, p in sorted(reg["passages"].items()):
        t = texts.get(pid)
        if t is None or str(p["doc_sha256"]) != sha:
            continue
        s0 = int(p["char_start"])
        if s0 <= a and b <= s0 + len(t):
            return {
                "passage_id": pid,
                "text": t,
                "char_start": s0,
                "doc_sha256": sha,
                "language": p.get("language"),
                "chunk_id": p.get("chunk_id"),
                "family": p.get("family"),
            }
    return None


def build_fixture(
    s1: Mapping[str, Any],
    doc_lang: Mapping[str, str | None],
    quotas: Mapping[str, int],
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    synthetic: frozenset[str] = frozenset(),
    raw_kept: frozenset[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], Counter[str]]:
    """(the fixture's accepted rows in pack order with their seeds, the fixture manifest, counts). THE PICK RULE (card
    r1 2.9, X-13; review r1 L-6): the seed document's language in CELLS, the seed document not a planted row, 4 or more
    facts WITH an evidence entry in a first-class-language document, the CORE marks set by the acceptance rule (2.6),
    and the item's real fields passing Q2 and Q4-Q8 AS WRITTEN (audit.item_rules; a skip is counted by its rule).
    THE FALLBACK (L-6 (b)): a fixture cell the pack cannot fill takes the next eligible item of any first-class cell
    (pack order), its cell label then a FIXTURE field (Q1 is run on fixture fields), counted."""
    counts: Counter[str] = Counter()
    rows: list[dict[str, Any]] = []
    filled: Counter[tuple[str, str]] = Counter()
    spare: list[Mapping[str, Any]] = []  # eligible items whose own cell was full, in pack order
    kept = raw_kept if raw_kept is not None else frozenset(str(d) for d in doc_lang)
    nxt = 0

    def eligible(prow: Mapping[str, Any]) -> tuple[str | None, str | None]:
        """(the seed document's language, None) or (None, the skip reason)."""
        qid = str(prow["qid"])
        rec = s1["accepted"].get(qid)
        reg = s1["registry"].get(qid)
        if rec is None or reg is None:
            return None, "s1_item_without_record"
        cid = str(reg["seed_key"]).split("|", 1)[1]
        seed_doc = next(
            (str(p["doc_sha256"]) for p in reg["passages"].values() if str(p["chunk_id"]) == cid),
            None,
        )
        lang = doc_lang.get(seed_doc) if seed_doc else None
        if lang not in C.CELLS:
            return None, "skipped:seed_language"
        if seed_doc in synthetic:
            return None, "skipped:planted_row"
        fc_facts = sum(
            1
            for f in rec["facts"]
            if any(doc_lang.get(str(x["doc_sha256"])) in C.CELLS for x in f["sources"])
        )
        if fc_facts < 4:
            return None, "skipped:under_4_first_class_facts"
        return str(lang), None

    def base_of(prow: Mapping[str, Any]) -> dict[str, Any] | None:
        """The item's real fields (no class, no cell label), or None (counted)."""
        qid = str(prow["qid"])
        rec = s1["accepted"][qid]
        reg = s1["registry"][qid]
        cid = str(reg["seed_key"]).split("|", 1)[1]
        seed_doc = next(
            str(p["doc_sha256"]) for p in reg["passages"].values() if str(p["chunk_id"]) == cid
        )
        texts = {
            pid: s1["passage_text"][qid][pid]
            for pid in reg["passages"]
            if pid in s1["passage_text"].get(qid, {})
        }
        st: Counter[str] = Counter()
        facts = []
        for f in rec["facts"]:
            ev = []
            for s in f["sources"]:
                sha, a, b = str(s["doc_sha256"]), int(s["char_start"]), int(s["char_end"])
                src = _passage_of(reg, texts, sha, a, b)
                if src is None:
                    st["entry_removed:no_seed_passage"] += 1
                    continue
                e, why = A.make_entry(src, s["quote"], canon_of, "seed", src["passage_id"])
                if e is None:
                    st[f"entry_removed:{why}"] += 1
                    continue
                ev.append(e)
            if ev:
                facts.append(
                    {
                        "statement": f["statement"],
                        "disagreement": bool(f.get("disagreement")),
                        "evidence": ev,
                    }
                )
            else:
                st["fact_removed"] += 1
        gold = [
            {
                "fact_id": f"g{k}",
                "statement": f["statement"],
                "core": True,
                "disagreement": f["disagreement"],
                "refs": [f"A:f{k}", f"B:s{k}"],
                "authors": ["A", "B"],
                "evidence": f["evidence"],
            }
            for k, f in enumerate(facts, 1)
        ]
        A.demote_core(
            gold, doc_lang, st
        )  # the CORE marks by the acceptance rule (r1 m-3), not "all CORE"
        counts.update(st)
        first = next((e["quote"] for f in gold for e in f["evidence"]), "")
        term = fixture_term(first)
        if term is None:
            counts["skipped:no_fixture_term"] += 1
            return None
        key = str(reg["seed_key"])
        seed_passages = []
        for pid in sorted(texts, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0):
            p = reg["passages"][pid]
            seed_passages.append(
                {
                    "passage_id": pid,
                    "chunk_id": p.get("chunk_id"),
                    "family": p.get("family"),
                    "doc_sha256": p["doc_sha256"],
                    "char_start": int(p["char_start"]),
                    "language": p.get("language"),
                    "title": None,
                    "text": texts[pid],
                }
            )
        return {
            "item_id": S.item_id(key),
            "seed_key": key,
            "question": rec["question"],
            "subject": "fixture",
            "terms": [term],
            "checklist": gold,
            "records": {"author": "fixture", "second": "fixture", "reconcile": "fixture"},
            "_seed": {"seed_key": key, "doc_sha256": seed_doc, "passages": seed_passages},
            "_s1": rec,
        }

    def take(base: Mapping[str, Any], cls: str, cell: str, fallback: bool) -> bool:
        row = {
            **base,
            "class": cls,
            "cell": cell,
            "language_pair": f"en>{cell}",
            "shape": C.SHAPES[cls][0],
            "_seed": {**base["_seed"], "class": cls, "cell": cell},
        }
        if fallback:
            row["_fallback_cell_label"] = True
        rules = AU.item_rules(strip([row]), kept, canon_of, family_of, doc_lang)
        bad = [q for q, v in rules.items() if v != "ok"]
        if bad:
            counts[f"skipped:rule:{bad[0]}"] += 1
            return False
        rows.append(row)
        filled[(cls, cell)] += 1
        counts["taken:fallback_cell_label" if fallback else "taken"] += 1
        return True

    for prow in s1["pack"]:
        if all(filled[(c, cell)] >= quotas[cell] for c in C.CLASSES for cell in C.CELLS):
            break
        lang, why = eligible(prow)
        if lang is None:
            counts[str(why)] += 1
            continue
        order = [C.CLASSES[nxt % 2], C.CLASSES[(nxt + 1) % 2]]
        cls = next((c for c in order if filled[(c, lang)] < quotas[lang]), None)
        if cls is None:
            counts["skipped:cell_full"] += 1
            spare.append(prow)
            continue
        base = base_of(prow)
        if base is not None and take(base, cls, lang, False):
            nxt += 1
    # L-6 (b): the cells the pack could not fill take the next eligible items of any cell, their labels fixture fields
    for cls in C.CLASSES:
        for cell in C.CELLS:
            while filled[(cls, cell)] < quotas[cell] and spare:
                base = base_of(spare.pop(0))
                if base is not None:
                    take(base, cls, cell, True)
            if filled[(cls, cell)] < quotas[cell]:
                counts["fixture_cell_unfilled"] += quotas[cell] - filled[(cls, cell)]
    pos: Counter[tuple[str, str]] = Counter()
    seeds = []
    for r in rows:
        pos[(r["class"], r["cell"])] += 1
        seeds.append(
            {
                "seed_key": r["seed_key"],
                "class": r["class"],
                "cell": r["cell"],
                "position": pos[(r["class"], r["cell"])],
                "stream": "fixture",
                "doc_sha256": r["_seed"]["doc_sha256"],
                "passages": [],
            }
        )
    man = {
        "seeds": seeds,
        "keys_sha256": sha_text("\n".join(s["seed_key"] for s in seeds)),
        "quotas": dict(quotas),
    }
    return rows, man, counts


def strip(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Pack rows without the rehearsal's private fields."""
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]


# ------------------------------------------------------------------------------------------------ the known-bad copies
#: one damaged copy (or input) for EVERY rule Q1-Q12 (review C.7): (name, the rule that must refuse it, the verdict)
KNOWN_BAD = (
    ("one quote altered", "Q6", C.FAIL),
    ("one item keyed by chunk id alone", "Q4", C.FAIL),
    ("one question removed from a cell", "Q1", C.FAIL),
    ("one seed from outside the draw order", "Q3", C.FAIL),
    ("one duplicate item id", "Q2", C.FAIL),
    ("one gold sha256 outside the kept manifest", "Q5", C.FAIL),
    ("the wrong store identity", "Q5", C.NO_READING),
    ("one entity question with gold in one passage", "Q7", C.FAIL),
    ("one checklist of 3 CORE facts", "Q8", C.FAIL),
    ("one rendered window with no disposition", "Q9", C.FAIL),
    ("an advisor call in a seat transcript", "Q10", C.NO_READING),
    ("an entity-store table in the statement list", "Q11", C.FAIL),
    ("one seed of the excluded pack", "Q11", C.FAIL),
    ("a gold field in the capture list", "Q12", C.FAIL),
)


def known_bad(
    pack: Sequence[Mapping[str, Any]], man: Mapping[str, Any], base: AU.Inputs
) -> dict[str, tuple[str, str, list[dict[str, Any]], dict[str, Any]]]:
    """{name: (its rule, its verdict, the damaged pack, the input fields that replace the known-good's)}; damage to a
    quote, a key, a floor or a count is made on REAL fields."""
    out: dict[str, tuple[str, str, list[dict[str, Any]], dict[str, Any]]] = {}

    def cp() -> list[dict[str, Any]]:
        return copy.deepcopy([dict(r) for r in pack])

    rules = {n: (r, v) for n, r, v in KNOWN_BAD}

    def put(name: str, p: list[dict[str, Any]], over: dict[str, Any] | None = None) -> None:
        out[name] = (*rules[name], p, over or {})

    p = cp()
    e = p[0]["checklist"][0]["evidence"][0]
    q = e["quote"]
    k = next(n for n, ch in enumerate(q) if ch.isalpha())
    e["quote"] = q[:k] + ("x" if q[k] != "x" else "y") + q[k + 1 :]
    put("one quote altered", p)
    p = cp()
    f = p[1]["checklist"][0]
    f["evidence"] = [
        {
            "chunk_id": "chunk-only",
            "canon_char_start": f["evidence"][0]["canon_char_start"],
            "canon_char_end": f["evidence"][0]["canon_char_end"],
        }
    ]
    put("one item keyed by chunk id alone", p)
    p = cp()
    p.pop(2)
    put("one question removed from a cell", p)
    p = cp()
    p[3]["seed_key"] = "R|00000000-0000-0000-0000-000000000000"
    put("one seed from outside the draw order", p)
    p = cp()
    p[5]["item_id"] = p[4]["item_id"]
    put("one duplicate item id", p)
    p = cp()
    p[6]["checklist"][0]["evidence"][0]["raw_sha256"] = "0" * 64
    put("one gold sha256 outside the kept manifest", p)
    put(
        "the wrong store identity",
        cp(),
        {"store": AU.Store(base.store.name, "0" * 64, base.store.present, False)},
    )
    p = cp()
    ent = next(r for r in p if r["class"] == "entity")
    for f in ent["checklist"]:
        for e in f["evidence"]:
            e["passage_ref"] = "one-passage"
    put("one entity question with gold in one passage", p)
    p = cp()
    n_core = 0
    for f in p[7]["checklist"]:
        if f["core"]:
            n_core += 1
            f["core"] = n_core <= 3
    put("one checklist of 3 CORE facts", p)
    disp = {k2: dict(v) for k2, v in base.dispositions.items()}
    sweep = {k2: dict(v) for k2, v in base.sweep.items()}
    iid = str(pack[8]["item_id"])
    sweep[iid] = {**sweep[iid], "windows_rendered": int(sweep[iid]["windows_rendered"]) + 1}
    put("one rendered window with no disposition", cp(), {"sweep": sweep, "dispositions": disp})
    seat = {k2: dict(v) for k2, v in base.seat_clean.items()}
    seat[str(pack[9]["item_id"])]["second"] = False
    put("an advisor call in a seat transcript", cp(), {"seat_clean": seat})
    m2 = {
        **man,
        "tables_read": [*man.get("tables_read", []), "claims"],
        "statements": [*man.get("statements", []), "SELECT 1 FROM km.claims LIMIT 1"],
    }
    put("an entity-store table in the statement list", cp(), {"manifest": m2})
    put(
        "one seed of the excluded pack",
        cp(),
        {"excluded_keys": frozenset({str(pack[10]["seed_key"])})},
    )
    rows = P.list_rows(pack)
    rows[0] = {**rows[0], "checklist": ["gold"]}
    put(
        "a gold field in the capture list",
        cp(),
        {
            "list_text": "".join(
                json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows
            )
        },
    )
    return out


def reserialise(
    pack: Sequence[Mapping[str, Any]], seed: int = C.PLANT_SEED
) -> list[dict[str, Any]]:
    """C1: the same pack with another record order, reversed key order and other whitespace, parsed back."""
    rows = list(pack)
    random.Random(seed).shuffle(rows)

    def rev(o: Any) -> Any:
        if isinstance(o, dict):
            return {k: rev(o[k]) for k in sorted(o, reverse=True)}
        if isinstance(o, list):
            return [rev(x) for x in o]
        return o

    text = "\n\n".join(json.dumps(rev(r), ensure_ascii=False, indent=3) for r in rows)
    return [json.loads(chunk) for chunk in text.split("\n\n")]


def whitespace_variants(
    pack: Sequence[Mapping[str, Any]], canon_of: Callable[[str], str | None], n: int = 12
) -> dict[str, int]:
    """C1 on the locator: real quotes re-typed with other whitespace runs (and without their ZWNJ) are located to the
    exact slice; the same damage on a wrong quote (one letter changed) is refused."""
    got = Counter()
    entries = [
        e
        for r in pack
        for f in r["checklist"]
        for e in f["evidence"]
        if re.search(r"\s", e["quote"])
    ]
    # quotes holding a format codepoint (the Farsi ZWNJ) first, half of the sample at most; then the rest in order
    zw = [e for e in entries if ZWNJ in e["quote"]][: n // 2]
    sample = zw + [e for e in entries if e not in zw][: n - len(zw)]
    for e in sample:
        q = e["quote"]
        got["tried"] += 1
        damaged = re.sub(r"\s+", "  \n ", q).replace(ZWNJ, "")
        src = {
            "text": canon_of(e["raw_sha256"]) or "",
            "char_start": 0,
            "doc_sha256": e["raw_sha256"],
            "language": e.get("language"),
        }
        # locate inside the quote's own neighbourhood so the first match is the stored one
        a, b = int(e["canon_char_start"]), int(e["canon_char_end"])
        lo = max(0, a - 50)
        src = {**src, "text": src["text"][lo : b + 50], "char_start": lo}
        got_e, _why = A.make_entry(src, damaged, canon_of, "seed", "x")
        if got_e is not None and got_e["quote"] == q and got_e["canon_char_start"] == a:
            got["located_exact"] += 1
        if ZWNJ in q:
            got["with_zwnj"] += 1
        k = next((m for m, ch in enumerate(damaged) if ch.isalpha()), None)
        if k is None:
            continue
        wrong = damaged[:k] + ("x" if damaged[k] != "x" else "y") + damaged[k + 1 :]
        bad_e, _why = A.make_entry(src, wrong, canon_of, "seed", "x")
        got["wrong_tried"] += 1
        if bad_e is None:
            got["wrong_refused"] += 1
    return dict(got)


# ------------------------------------------------------------------------------------------------ the staging exercise
def stand_in_transcript(
    d: Path,
    name: str,
    prompt: Path,
    agent: str,
    reads: Sequence[Path],
    write: Path,
    *,
    advisor: bool = False,
) -> Path:
    """A stand-in subagent transcript in the harness shape (the task text is the prompt path)."""
    d.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = [
        {
            "type": "user",
            "timestamp": "2099-01-01T00:00:00Z",
            "message": {"role": "user", "content": str(prompt)},
        }
    ]
    calls = [("Read", str(p)) for p in reads] + [("Write", str(write))]
    for i, (tool, path) in enumerate(calls):
        content: list[dict[str, Any]] = [
            {"type": "tool_use", "id": f"tu_{name}_{i}", "name": tool, "input": {"file_path": path}}
        ]
        rows.append(
            {
                "type": "assistant",
                "message": {
                    "id": f"msg_{name}_{i}",
                    "role": "assistant",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                    "content": content,
                },
            }
        )
    if advisor:
        rows.append(
            {
                "type": "assistant",
                "message": {
                    "id": f"msg_{name}_adv",
                    "role": "assistant",
                    "usage": {},
                    "content": [
                        {
                            "type": "server_tool_use",
                            "id": f"st_{name}",
                            "name": "advisor",
                            "input": {},
                        }
                    ],
                },
            }
        )
    f = d / f"{name}.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (d / f"{name}.meta.json").write_text(json.dumps({"agentType": agent}), encoding="utf-8")
    return f


def _dispatch_stub(
    run: Path,
    rec: Mapping[str, Any],
    outputs: Callable[[Mapping[str, Any]], list[dict[str, Any]]],
    tdir: Path,
    advisor_shard: str | None = None,
) -> dict[str, int]:
    got = Counter()
    for s in rec["shards"]:
        S.mark(run, s["shard_id"])
        units = read_jsonl(Path(s["render_path"]))
        Path(s["output_path"]).write_text(
            dump_jsonl([o for u in units for o in outputs(u)]), encoding="utf-8"
        )
        t = stand_in_transcript(
            tdir / s["shard_id"],
            s["shard_id"],
            Path(s["prompt_path"]),
            rec["agent"],
            [Path(s["prompt_path"]), S.rubric_path(rec["seat"]), Path(s["render_path"])],
            Path(s["output_path"]),
            advisor=s["shard_id"] == advisor_shard,
        )
        rc, _sum = S.audit(run, s["shard_id"], [t.parent])
        got["clean" if rc == 0 else "unclean"] += 1
    return dict(got)


def staging_exercise(
    root: Path,
    rows: Sequence[Mapping[str, Any]],
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    tree: W.CanonTree,
    frame_docs: Sequence[str],
    language_of: Mapping[str, str | None],
    *,
    agents_dir: Path,
) -> dict[str, Any]:
    """Stage the three seats on four fixture seeds (two a class), answer with stub outputs and stand-in transcripts,
    audit every shard, and accept by the kit's own code. One extra stand-in with an advisor call must audit unclean."""
    from . import window as WN

    run = Path(root).absolute()
    if (run / "stage").exists():
        raise Refused(f"{run}: the exercise root is used once")
    pick = [r for r in rows if r["class"] == "entity"][:2] + [
        r for r in rows if r["class"] == "broad"
    ][:2]
    seeds = []
    for r in pick:
        seeds.append({**r["_seed"], "position": 1, "stream": "fixture", "cell": r["cell"]})
    seeds_p, man_p = WN.draw_paths(run)
    sha = WN.dump_seeds(seeds_p, seeds)
    from .draw import languages_sha

    man = {
        "seeds": [{k: s[k] for k in ("seed_key", "class", "cell", "position")} for s in seeds],
        "passages_sha256": sha,
        "quotas": {c: 1 for c in C.CELLS},
        "doc_languages": dict(sorted(language_of.items())),
        "doc_languages_sha256": languages_sha(language_of),
    }
    man_p.parent.mkdir(parents=True, exist_ok=True)
    man_p.write_text(json.dumps(man, sort_keys=True), encoding="utf-8")
    by_seed = {S.seed_id(r["seed_key"]): r for r in pick}
    tdir = local_only(run / "local-only" / "transcripts")

    def author_out(u: Mapping[str, Any]) -> list[dict[str, Any]]:
        r = by_seed[u["seed_id"]]
        facts = []
        for k, f in enumerate(r["checklist"], 1):
            srcs = [{"passage_id": e["source_ref"], "quote": e["quote"]} for e in f["evidence"]]
            facts.append(
                {
                    "fact_id": f"f{k}",
                    "statement": f["statement"],
                    "core": True,
                    "disagreement": False,
                    "sources": srcs,
                }
            )
        return [
            {
                "seed_id": u["seed_id"],
                "class": r["class"],
                "question": r["question"],
                "language": "en",
                "shape": r["shape"],
                "subject": r["subject"],
                "spellings": [{"term": t, "proposed": False} for t in r["terms"]],
                "facts": facts,
            }
        ]

    rec_a = WN.author_stage(run, "main", agents_dir=agents_dir)
    aud_a = _dispatch_stub(run, rec_a, author_out, tdir)
    acc_a = WN.author_accept(run, canon_of, family_of)
    rec_b = WN.second_stage(run, tree, frame_docs, agents_dir=agents_dir)

    def second_out(u: Mapping[str, Any]) -> list[dict[str, Any]]:
        r = next(x for x in pick if x["item_id"] == u["item_id"])
        facts = [
            {
                "fact_id": f"s{k}",
                "statement": f["statement"],
                "core": True,
                "sources": [
                    {"passage_id": e["source_ref"], "quote": e["quote"]} for e in f["evidence"]
                ],
            }
            for k, f in enumerate(r["checklist"], 1)
        ]
        return [
            {
                "item_id": u["item_id"],
                "facts": facts,
                "windows": [
                    {"window_id": w["window_id"], "disposition": "no_new_fact"} for w in u["pool"]
                ],
            }
        ]

    aud_b = _dispatch_stub(run, rec_b, second_out, tdir)
    acc_b = WN.second_accept(run, canon_of)
    rec_c = WN.reconcile_stage(run, canon_of, agents_dir=agents_dir)

    def reconcile_out(u: Mapping[str, Any]) -> list[dict[str, Any]]:
        dec = []
        a_refs = [f["ref"] for f in u["facts"] if f["ref"].startswith("A:")]
        for f in u["facts"]:
            if f["ref"].startswith("A:"):
                dec.append({"ref": f["ref"], "decision": "keep", "core": True})
            else:
                n = int(f["ref"].split(":s", 1)[1])
                tgt = a_refs[min(n, len(a_refs)) - 1]
                dec.append({"ref": f["ref"], "decision": "merge", "merge_into": tgt})
        return [
            {"item_id": u["item_id"], "question": "keep", "question_reason": None, "facts": dec}
        ]

    aud_c = _dispatch_stub(run, rec_c, reconcile_out, tdir)
    acc_c = WN.reconcile_accept(run, family_of)
    # the advisor refusal: one more reconcile wave on a fresh copy is not possible (staged once), so the advisor
    # stand-in is audited against a SECOND shard re-marked with its output moved aside
    s0 = rec_b["shards"][0]
    out_p = Path(s0["output_path"])
    keep = out_p.read_bytes()
    out_p.rename(out_p.with_suffix(".moved"))
    S.mark(run, s0["shard_id"])
    out_p.write_bytes(keep)
    t = stand_in_transcript(
        tdir / "advisor",
        s0["shard_id"] + "-adv",
        Path(s0["prompt_path"]),
        rec_b["agent"],
        [Path(s0["prompt_path"]), Path(s0["render_path"])],
        out_p,
        advisor=True,
    )
    rc, _sum = S.audit(run, s0["shard_id"], [t.parent])
    st = WN.load_state(run)
    return {
        "author_shards": len(rec_a["shards"]),
        "second_shards": len(rec_b["shards"]),
        "reconcile_shards": len(rec_c["shards"]),
        "audits": {"author": aud_a, "second": aud_b, "reconcile": aud_c},
        "advisor_refused": rc != 0,
        "author_outcomes": acc_a["outcomes"],
        "second_outcomes": acc_b["outcomes"],
        "reconcile_outcomes": acc_c["outcomes"],
        "reconciled": len(st["reconcile"]),
        "seeds": len(seeds),
        "transcripts": str(tdir),
    }


# ------------------------------------------------------------------------------------------------ the whole rehearsal
def fixture_exclusions(
    s1: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> tuple[frozenset[str], frozenset[str]]:
    """Q11's FIXTURE excluded-pack list (card r1 2.9): the S1 pack's other items (seed keys and seed documents), so
    the clause runs on real keys while the fixture's own items (the pack's) are not in it."""
    own_keys = {str(r["seed_key"]) for r in rows}
    own_docs = {str(r["_seed"]["doc_sha256"]) for r in rows}
    keys: set[str] = set()
    docs: set[str] = set()
    for prow in s1["pack"]:
        reg = s1["registry"].get(str(prow["qid"]))
        if reg is None or str(reg["seed_key"]) in own_keys:
            continue
        keys.add(str(reg["seed_key"]))
        cid = str(reg["seed_key"]).split("|", 1)[1]
        docs |= {
            str(p["doc_sha256"]) for p in reg["passages"].values() if str(p["chunk_id"]) == cid
        }
    return frozenset(keys), frozenset(docs - own_docs)


def audit_inputs(
    rows: Sequence[Mapping[str, Any]],
    man: Mapping[str, Any],
    draw_man: Mapping[str, Any],
    store: AU.Store,
    raw_kept: frozenset[str],
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    tree_files: int,
    sweep: Mapping[str, Any],
    bprime: frozenset[str],
    kit_sha: str,
    doc_language: Mapping[str, str | None],
    synthetic: frozenset[str],
    excluded: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset()),
) -> Callable[..., AU.Inputs]:
    """make(pack=None, **fields): the known-good inputs, or a damaged pack's (its capture list re-written by the
    writer when the writer accepts it), with any input field replaced."""
    import dataclasses

    pack = strip(rows)
    disp = {
        r["item_id"]: {
            f"w{n}": "no_new_fact"
            for n in range(1, int(sweep[r["item_id"]]["windows_rendered"]) + 1)
        }
        for r in rows
    }
    fman = {
        **man,
        "statements": draw_man.get("statements", []),
        "tables_read": draw_man.get("tables_read", []),
    }

    def make(p: Sequence[Mapping[str, Any]] | None = None, **over: Any) -> AU.Inputs:
        pk = [dict(x) for x in (p if p is not None else pack)]
        try:
            lt = P.list_text(pk)
        except Refused:
            lt = P.list_text(pack)
        got = AU.Inputs(
            pack=pk,
            quotas=man["quotas"],
            manifest=fman,
            manifest_sha=sha_text(json.dumps(fman, sort_keys=True)),
            redraw_keys_sha=man["keys_sha256"],
            outcomes={},
            excluded_docs=excluded[1],
            excluded_keys=excluded[0],
            store=store,
            raw_kept=raw_kept,
            canon_of=canon_of,
            family_of=family_of,
            canon_files=tree_files,
            sweep=sweep,
            dispositions=disp,
            seat_clean={
                r["item_id"]: {"author": True, "second": True, "reconcile": True} for r in pk
            },
            list_text=lt,
            bprime=bprime,
            kit_sha=kit_sha,
            doc_language=doc_language,
            synthetic=synthetic,
            fixture_fields={
                "Q1": "class labels and cells (items placed in another cell by the L-6 fallback "
                f"{sum(1 for r in rows if r.get('_fallback_cell_label'))})",
                "Q3": "the fixture manifest (the items' seed keys in pack order)",
                "Q9": "SECOND dispositions",
                "Q10": "three seat records",
                "Q11": "a FIXTURE excluded-pack list (the S1 pack's other items); the statement list is the real draw "
                "tool's; the planted-row clause on the real manifest",
            },
        )
        return dataclasses.replace(got, **over) if over else got

    return make


def term_count_lines(
    tree: W.CanonTree, rows: Sequence[Mapping[str, Any]]
) -> tuple[list[str], bool]:
    """Review B.2's count line, per fixture term: files hit as a whole word (card r0's rule) and by the stem rule.
    Counts and the term's script only (no term text, r1 K-8). Then THE READING (review r1 L-7): the rehearsal holds at
    least one Cyrillic and one Arabic-script fixture term, and for each such term files hit by the rule >= files hit
    as a whole word. Returns (lines, the reading holds)."""
    out = []
    held = {"cyrillic": [0, 0], "arabic": [0, 0]}  # [terms, terms where rule >= whole word]
    for n, r in enumerate(rows, 1):
        for t in r["terms"]:
            _s, whole = W.term_hits(tree, t, W.whole_word_re(t))
            _s, rule = W.term_hits(tree, t, W.term_re(t))
            sc = W.script_of(t)
            out.append(
                f"C1 SWEEP term {n:02d} script {sc} | files hit as a whole word {len(whole)} | files "
                f"hit by the rule {len(rule)}"
            )
            if sc in held:
                held[sc][0] += 1
                held[sc][1] += int(len(rule) >= len(whole))
    ok = all(v[0] >= 1 and v[1] == v[0] for v in held.values())
    out.append(
        "C1 SWEEP reading (review r1 L-7): at least one Cyrillic and one Arabic-script fixture term, and for each, "
        "files hit by the rule >= files hit as a whole word | Cyrillic terms "
        f"{held['cyrillic'][0]} (holding {held['cyrillic'][1]}) | Arabic-script terms {held['arabic'][0]} (holding "
        f"{held['arabic'][1]}) -> {'PASS' if ok else 'FAIL'}"
    )
    return out, ok


def meter_both_ways(run: Path, tdir: Path) -> dict[str, int]:
    """Review B.1's rehearsal of the meter on the exercise's stand-in transcripts: GO at 71,000,000 (exit 0), STOP at
    a total under the billed tokens (exit 3), and a spent shard with no transcript REFUSED (exit 2)."""
    import contextlib
    import io

    from . import cli

    wave = S.stage_records(run, "reconcile")[0]["wave"]
    base = ["meter", "--runs", str(run), "--wave", wave, "--ruling", C.APPROVED_RULING]
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        go = cli.main([*base, "--transcripts", str(tdir), "--approved", str(C.APPROVED_TOTAL)])
        stop = cli.main([*base, "--transcripts", str(tdir), "--approved", "1"])
        empty = tdir.parent / "no-transcripts"
        empty.mkdir(exist_ok=True)
        refused = cli.main(
            [*base, "--transcripts", str(empty), "--approved", str(C.APPROVED_TOTAL)]
        )
    return {"go": go, "stop": stop, "refused": refused}
