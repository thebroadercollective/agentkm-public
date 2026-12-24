"""XPROMPT — M12, THE RULE BEFORE THE TAG (TASKPLAN-XB2 r2 XB2-D, B4's pre-tag half; CARD-XPROMPT 7.1; m7, m14).

Kind and type against a blind read, at S3 only. This module holds the DRAW, the LABEL-FILE SCHEMA, the SCORER of a
label file and a SYNTHESIZED label file for C3; no kit, no reader type, no staging (those are XB2-S3A's, after S2).

  draw          THE ONLY WRITER of m12-draw.json (m7), called ONCE on the frozen Leg R manifest (it refuses to
                overwrite). Per language: the language's documents in the draw's pick order (the manifest's order:
                pass-1 picks, then fill picks, legr_draw_notes.pick_order), each document's chunks ordered by md5 of
                '<chunk_id>:<seed>:m12' (seed = ``m12.seed``, which ``m12.seed_note`` states is ``legr_draw.seed``),
                then ROUND-ROBIN over the documents, so any prefix of n >= the language's document count (20 in en
                and ru, 8 in zh and fa at the (B) draw; ``m12.order``) covers every document; nothing here types a
                document count. A chunk whose own language differs from its document's is in
                no M12 draw (counted; ``m12.other_language_chunks``, pinned verbatim).
                UNITS ARE A PREFIX of that order; n per language is the size rule's (S3A), never chosen after a look.
  synth-labels  a label file whose reads are synthesized from P4's lowercase rule over the pooled units (cased
                scripts: a lowercase common noun -> G, else N; Han / Arabic script -> U), for C3's S3 half (KG1, KB4,
                KB6 are XB2-E's synthesized OUTPUTS scored against it). NOT A READING by construction.
  score         a label file + the T1 and X side files + the draw prefix -> m12.json (figures per language with the
                paired document intervals of L3's and L5's differences; ``verdict s3`` applies L3-L6 and N7).

THE UNIT: one drawn chunk with every DISTINCT surface T1 or X listed for it (the surface component of production's
union key ``unit_extract.entity_key``: the exact string, no fold; EVAL.12), arm hidden. T2 is not pooled (card 7.1).
THE LABEL FILE (schema "xp-m12-labels/1", local-only: it holds surfaces): ``units`` [{chunk_id, surface, reads:
[{kind: N|G|H|V|O|U, type: one of m12.label.type}, ...]}] (two reads, a third on a split), ``known_answer`` {planted,
missed, stop} as the kit's own stop rule reads its planted units (N7).
CONSOLIDATION (m12.consolidation): per read the STRICT collapse by ``m12.name_map`` (N name; G, H, V, O not a name;
U unsure); final = the two reads when they agree, else the third when it equals one of them, else UNRESOLVED; the
final TYPE by the same rule over the reads' types, and the final LETTER GROUP (N or G / H, V or O / U) by the same
rule over the reads' letters. THE VERDICT MAP (m12.name_map_concept, r1): a surface whose final type is concept
counts as a name when its letter (the consolidated group) is N or G; H, V and O stay not a name whatever the type. The
strict map (N only) is printed beside every figure, no act; with it L3 under the strict map and the share of X's
named entries that are names only by the clause (m12.strict_map_print; ``verdict s3`` relays a PASS that holds only
by the clause). unsure and UNRESOLVED (per map) are in no numerator and no denominator, counted; the verdict map's
share is what ``verdict s3`` reads against ``m12.unresolved_max_share`` (m12.no_reading_word).
THE TYPE QUESTION (m12.addendum, m12-addendum-r0.txt beside the card, fixed before the tag): every item gets a KIND
letter and a TYPE (one of the ten or none) whatever its letter; a label file of record carries ``addendum_sha256``
equal to ``m12.addendum_sha256`` (the kit's reader text), else the scorer refuses. SIZE: an n under
``m12.chunks_min_per_language`` is one owner line (OQ-M12, m12.size_rule): printed by ``draw`` (available) and
``score`` (n), never a silent run.
FIGURES per language (card 7.1): X's KIND per (chunk, surface) = named if every X record of it is named, generic if
every one is generic, else mixed (in no numerator, counted); FH = of X's named entries the share not a name; LH = of
X's generic entries the share a name; T_nn = of all T1 entries the share not a name; NR_T / NR_X = of the surfaces
that are a name, the share each arm listed; type agreement on X's named entries (X's coarse_type equal to the final
type; printed). L3's difference T_nn - FH and L5's NR_T - NR_X with the 95 % PAIRED DOCUMENT interval of
``xc2.score._boot_ratio_diff`` (imported; the rules' bootstrap seed).

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xprompt.m12 draw --manifest M --rules RULES --out m12-draw.json
    python -m xprompt.m12 synth-labels --draw D --n N --t1 RUN --x RUN --out labels.json
    python -m xprompt.m12 score --draw D --n N --t1 RUN --x RUN --labels L --rules RULES --out m12.json \\
        [--not-a-reading]

``--n`` is one integer for every language or a JSON object {language: n}. Output files: the draw and the label file
hold ids / surfaces (local-only); m12.json holds counts, rates and hashes only. No model, no DB.
Exit codes: 0 done, 2 refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from xprompt import margins as MG

DRAW_SCHEMA = "xp-m12-draw/1"
LABELS_SCHEMA = "xp-m12-labels/1"
M12_SCHEMA = "xp-m12/1"
NAME, NOT_NAME, UNSURE, UNRESOLVED = "name", "not a name", "unsure", "UNRESOLVED"
#: the prose of the rules data this module implements, verbatim (path -> text)
IMPLEMENTED_PROSE: dict[tuple[str, ...], str] = {
    ("m12", "order"): (
        "round-robin over the language's documents (documents in the draw's pick order), within a document "
        "the chunks by md5 of '<chunk_id>:<seed>:m12'; any prefix of n >= the language's document count "
        "covers every document (20 in en and ru, 8 in zh and fa; chunks_min 26 covers them)"
    ),
    ("m12", "seed_note"): "the <seed> of the order below is legr_draw.seed",
    ("m12", "other_language_chunks"): (
        "excluded: a language's M12 draw takes its own-language documents' chunks whose CHUNK language is "
        "that language; a chunk of another language is in no M12 draw"
    ),
    ("m12", "x_kind"): (
        "named if every X record of the (chunk, surface) is named, generic if every one is generic, else mixed (in "
        "no numerator, counted)"
    ),
    ("m12", "consolidation"): (
        "two reads agree on the collapse: final; else the third read when it equals one of them; else UNRESOLVED; "
        "unsure and UNRESOLVED are in no numerator and no denominator, counted; above 0.10 of a language's surfaces: "
        "NO READING for that language"
    ),
    ("m12", "name_map_concept"): (
        "a surface whose final type is concept counts as a name when its letter is N or G (the prompt's "
        "'established term'; the ROWS rubric files a concept under G); H, V and O stay not a name whatever the "
        "type: the VERDICT map; the strict map (N only) is printed beside it, no act"
    ),
    ("m12", "concept_clause_inputs"): (
        "the clause reads CONSOLIDATED fields only: the final letter group (N or G / H, V or O / U) and the final "
        "type, each consolidated by the consolidation rule below over the reads, like the strict collapse"
    ),
    ("m12", "strict_map_print"): (
        "S3 prints L3 under the strict map and the share of X's named entries that are names only by the clause; a "
        "PASS whose L3 holds only under the clause says so in its relay"
    ),
    ("m12", "addendum"): (
        "m12-addendum-r0.txt beside the card: the type question's wording, fixed before the tag; it replaces the "
        "rubric's INPUT and OUTPUT paragraphs (one unit = one passage with its items; one output line an item, with "
        "a type)"
    ),
}
ARMS_POOLED = ["T1", "X"]
CONCEPT = "concept"
#: the letters m12.name_map_concept lets the concept clause act on (pinned verbatim above); the groups consolidated
LETTER_GROUP = {"N": "N|G", "G": "N|G", "H": "H|V|O", "V": "H|V|O", "O": "H|V|O", "U": "U"}
CONCEPT_GROUP = "N|G"


def check(rules: Mapping[str, Any]) -> None:
    probs = MG.prose_problems(rules, IMPLEMENTED_PROSE)
    if list(MG.get(rules, "m12", "arms_pooled")) != ARMS_POOLED:
        probs.append("m12/arms_pooled: not the T1 and X this code pools")
    if probs:
        raise MG.Refused("rules data: " + "; ".join(probs))


def md5_hex(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()  # noqa: S324 - an order key, not a security use


# ------------------------------------------------------------------------------------------------- the draw
def order_language(
    docs: Sequence[tuple[str, Sequence[tuple[str, str]]]], lang: str, seed: str
) -> tuple[list[dict[str, Any]], int]:
    """One language's M12 order: ``docs`` = [(doc_id, [(chunk_id, chunk_language), ...])] in the draw's seeded order.
    Returns (the round-robin order [{chunk_id, doc_id, doc_rank, round}], chunks not drawn for their language)."""
    per_doc: list[list[str]] = []
    off = 0
    for _doc_id, chunks in docs:
        own = [cid for cid, cl in chunks if cl == lang]
        off += len(chunks) - len(own)
        per_doc.append(sorted(own, key=lambda c: (md5_hex(f"{c}:{seed}:m12"), c)))
    out: list[dict[str, Any]] = []
    rnd = 0
    while any(rnd < len(c) for c in per_doc):
        for i, (doc_id, _chunks) in enumerate(docs):
            if rnd < len(per_doc[i]):
                out.append(
                    {"chunk_id": per_doc[i][rnd], "doc_id": doc_id, "doc_rank": i, "round": rnd}
                )
        rnd += 1
    return out, off


def draw(rules: Mapping[str, Any], manifest: Path, rules_path: Path) -> dict[str, Any]:
    from xprompt import legr_dataset as LDS

    check(rules)
    legr = LDS.load(manifest, rules_path=rules_path)
    seed = _seed(rules)
    out: dict[str, Any] = {
        "schema": DRAW_SCHEMA,
        "manifest_sha256": legr.manifest_sha256,
        "draw_block_sha256": legr.manifest.get("draw_block_sha256"),
        "seed": seed,
        "seed_source": "m12.seed (= legr_draw.seed, m12.seed_note)",
        "chunk_language_rule": str(MG.get(rules, "m12", "other_language_chunks")),
        "rule": str(MG.get(rules, "m12", "order")),
        "by_language": {},
    }
    for lang, doc_ids in sorted(legr.by_language().items()):
        docs = []
        for d in doc_ids:
            chunks = legr._doc_file(d)["doc"]["chunks"]
            docs.append((d, [(str(c["chunk_id"]), str(c["language"])) for c in chunks]))
        out["by_language"][lang] = _language_block(rules, docs, lang, seed)
    return out


def _seed(rules: Mapping[str, Any]) -> str:
    seed = str(MG.get(rules, "m12", "seed"))
    if seed != str(MG.get(rules, "legr_draw", "seed")):
        raise MG.Refused("rules data: m12.seed is not legr_draw.seed (m12.seed_note says it is)")
    return seed


def _language_block(
    rules: Mapping[str, Any],
    docs: Sequence[tuple[str, Sequence[tuple[str, str]]]],
    lang: str,
    seed: str,
) -> dict[str, Any]:
    """One language of a draw document: the order (``order_language``) and its counts."""
    order, off = order_language(docs, lang, seed)
    covered_at = next(
        (
            i + 1
            for i in range(len(order))
            if len({o["doc_id"] for o in order[: i + 1]}) == len(docs)
        ),
        None,
    )
    return {
        "documents": len(docs),
        "available": len(order),
        "under_chunks_min": len(order) < int(MG.number(rules, "m12", "chunks_min_per_language")),
        "not_drawn_other_language": off,
        "prefix_covering_every_document": covered_at,
        "order": order,
    }


#: the chunk frames the S3 door's draw reads (xprompt.s0_adapter's frames of S0's draw rows; legr_score.FRAMES_SCHEMA)
S0_FRAMES_SCHEMA = "xp-frames/1"


def s0_draw(rules: Mapping[str, Any], frames: Path) -> dict[str, Any]:
    """THE S3 DOOR's M12-shaped draw (TASKPLAN-XB2 3.9 CN-13 (a); card 18 O1 LEG R HALF): over S0's draw rows, the
    frames file's documents (each with its language; documents in id order, the S0 draw's row order), by the same
    ``order_language`` and ``m12.seed`` as the draw of record. Not ``draw``: it reads no Leg R manifest and writes
    nothing; the door takes every chunk (n = available, 24 a language on S0). NOT A READING."""
    check(rules)
    raw = json.loads(Path(frames).read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or raw.get("schema") != S0_FRAMES_SCHEMA:
        raise MG.Refused(f"{Path(frames).name}: not a frames file of schema {S0_FRAMES_SCHEMA!r}")
    seed = _seed(rules)
    by_lang: dict[str, list[tuple[str, list[tuple[str, str]]]]] = {}
    for doc_id in sorted(raw.get("documents") or {}):
        doc = raw["documents"][doc_id]
        chunks = [(str(c["chunk_id"]), str(c["language"])) for c in doc.get("chunks") or []]
        by_lang.setdefault(str(doc["language"]), []).append((str(doc_id), chunks))
    if not by_lang:
        raise MG.Refused(f"{Path(frames).name}: no document")
    return {
        "schema": DRAW_SCHEMA,
        "material": "S0's draw rows (the S3 door, card 18 O1): not the draw of record",
        "frames_sha256": MG.sha256_file(Path(frames)),
        "manifest_sha256": None,
        "seed": seed,
        "seed_source": "m12.seed (= legr_draw.seed, m12.seed_note)",
        "chunk_language_rule": str(MG.get(rules, "m12", "other_language_chunks")),
        "rule": str(MG.get(rules, "m12", "order")),
        "by_language": {
            lang: _language_block(rules, docs, lang, seed) for lang, docs in sorted(by_lang.items())
        },
        "stamp": "NOT A READING",
    }


def addendum_door(
    rules: Mapping[str, Any], labels: Mapping[str, Any], not_a_reading: bool
) -> list[str]:
    """A label file of record is bound to the type question it was read under: its ``addendum_sha256`` equals
    ``m12.addendum_sha256`` (m12.addendum), else refused; NOT A READING notes it."""
    if labels.get("addendum_sha256") == MG.get(rules, "m12", "addendum_sha256"):
        return []
    if not not_a_reading:
        raise MG.Refused(
            "label file: addendum_sha256 is not m12.addendum_sha256 (the type question)"
        )
    return ["NOT A READING: the label file is not bound to m12.addendum_sha256"]


def small_n_notes(rules: Mapping[str, Any], n: Mapping[str, int]) -> list[str]:
    """m12.size_rule: n under ``m12.chunks_min_per_language`` is one owner line (OQ-M12), printed."""
    lo = int(MG.number(rules, "m12", "chunks_min_per_language"))
    return [
        f"OQ-M12: n {k} for {lang} is under m12.chunks_min_per_language {lo} (one owner line)"
        for lang, k in sorted(n.items())
        if int(k) < lo
    ]


# ------------------------------------------------------------------------------------------------- units
def parse_n(arg: str, langs: Sequence[str]) -> dict[str, int]:
    s = arg.strip()
    if s.startswith("{"):
        d = json.loads(s)
        return {str(k): int(v) for k, v in d.items()}
    return {lang: int(s) for lang in langs}


def prefix(draw_doc: Mapping[str, Any], n: Mapping[str, int]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for lang, blk in sorted((draw_doc.get("by_language") or {}).items()):
        if lang not in n:
            continue
        k = int(n[lang])
        if k < 1 or k > len(blk["order"]):
            raise MG.Refused(f"m12: n {k} for {lang} outside 1..{len(blk['order'])}")
        out[lang] = list(blk["order"][:k])
    return out


def side_entities(run_dir: Path, role: str) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """chunk_id -> surface -> the run's entity records of it (from the side file; role checked on every row)."""
    from xprompt import sidefile as SF

    run = SF.load_run(run_dir)
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for row in run.rows("side"):
        if str(row.get("run")) != role:
            raise MG.Refused(
                f"m12: a side row of {run_dir.name} is run {row.get('run')!r}, not {role}"
            )
        for ch in row.get("chunks") or []:
            ents = out.setdefault(str(ch["chunk_id"]), {})
            for e in ch.get("entities") or []:
                ents.setdefault(str(e.get("surface")), []).append(dict(e))
    return out


def pooled_units(
    pref: Mapping[str, Sequence[Mapping[str, Any]]],
    t1: Mapping[str, Mapping[str, Any]],
    x: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """lang -> [{chunk_id, doc_id, surfaces: sorted distinct surfaces of T1 and X}] (a chunk absent from a run's
    side file contributes nothing for that run; counted by the scorer)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for lang, rows in pref.items():
        for o in rows:
            cid = str(o["chunk_id"])
            surf = sorted(set(t1.get(cid, {})) | set(x.get(cid, {})))
            out.setdefault(lang, []).append(
                {"chunk_id": cid, "doc_id": o["doc_id"], "surfaces": surf}
            )
    return out


# ------------------------------------------------------------------------------------------------- labels
def strict(rules: Mapping[str, Any], letter: Any) -> str:
    nm = MG.get(rules, "m12", "name_map")
    v = nm.get(str(letter))
    if v is None:
        raise MG.Refused(f"m12: a read's kind {letter!r} is not in m12.name_map")
    return {"name": NAME, "not a name": NOT_NAME, "unsure": UNSURE}[str(v)]


def consolidate(values: Sequence[Any]) -> Any:
    """The card's rule on any field: two reads agree -> that; else the third when it equals one of them; else
    UNRESOLVED (fewer than two reads: UNRESOLVED)."""
    v = list(values)
    if len(v) < 2:
        return UNRESOLVED
    if v[0] == v[1]:
        return v[0]
    if len(v) >= 3 and v[2] in (v[0], v[1]):
        return v[2]
    return UNRESOLVED


def final_label(rules: Mapping[str, Any], reads: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    types = list(MG.get(rules, "m12", "label", "type"))
    for r in reads:
        if r.get("type") not in types:
            raise MG.Refused(f"m12: a read's type {r.get('type')!r} is not one of m12.label.type")
    s = consolidate([strict(rules, r.get("kind")) for r in reads])
    t = consolidate([r.get("type") for r in reads])
    g = consolidate([LETTER_GROUP[str(r.get("kind"))] for r in reads])
    verdict = NAME if (t == CONCEPT and g == CONCEPT_GROUP) else s
    return {
        "strict": s,
        "type": t,
        "letters": g,
        "final": verdict,
        "by_clause": verdict == NAME and s != NAME,
    }


def synth_labels(units: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """Two equal reads per surface from P4's lowercase rule (census copy): lowercase common noun -> G, testable and
    not lowercase -> N, untestable script -> U; type "none" on every read (so the concept clause never acts on a
    synthesized label). NOT A READING: the C3 truth for synthesized outputs only."""
    from xprompt import census

    p4 = census.p4lib()
    rows = []
    for lang in sorted(units):
        for u in units[lang]:
            for s in u["surfaces"]:
                lw = p4.t_lower(s)
                rd = {"kind": "U" if lw is None else ("G" if lw else "N"), "type": "none"}
                rows.append({"chunk_id": u["chunk_id"], "surface": s, "reads": [rd, dict(rd)]})
    return {
        "schema": LABELS_SCHEMA,
        "addendum_sha256": None,
        "synthesized": "P4 lowercase rule (census copy); NOT A READING",
        "known_answer": {"planted": 0, "missed": 0, "stop": False},
        "units": rows,
    }


#: the seeded-truth label file's key: kb11_side's (the chunk id, U+001E, the surface)
TRUTH_KEY_SEP = "\x1e"


def seeded_labels(
    units: Mapping[str, Sequence[Mapping[str, Any]]], shares: Mapping[str, float], seed: str
) -> dict[str, Any]:
    """THE S3 DOOR's seeded-truth label file (TASKPLAN-XB2 3.9 CN-13 (b); card 18 O1; DESIGN-S3DOOR section 2): over
    ``pooled_units``' output, per language the (chunk, surface) keys ``synth.choose(keys, shares[language], seed,
    "s3-truth:<language>")`` picks are labelled G (not a name), the rest N (a name); two equal reads a surface, type
    "none" (the concept clause never acts); known_answer planted 0. The shares and the seed are the caller's (the
    door's constants; the rules file carries none). Marked synthesized: ``m12 score`` takes it only NOT A READING."""
    from xprompt import synth as SY

    missing = sorted(lang for lang in units if lang not in shares)
    if missing:
        raise MG.Refused(f"seeded labels: no truth share for {missing}")
    rows: list[dict[str, Any]] = []
    truth: dict[str, dict[str, Any]] = {}
    for lang in sorted(units):
        keys = sorted(
            {f"{u['chunk_id']}{TRUTH_KEY_SEP}{s}" for u in units[lang] for s in u["surfaces"]}
        )
        g = set(SY.choose(keys, float(shares[lang]), seed, f"s3-truth:{lang}"))
        truth[lang] = {"share": float(shares[lang]), "keys": len(keys), "G": len(g)}
        for k in keys:
            cid, surface = k.split(TRUTH_KEY_SEP, 1)
            rd = {"kind": "G" if k in g else "N", "type": "none"}
            rows.append({"chunk_id": cid, "surface": surface, "reads": [rd, dict(rd)]})
    return {
        "schema": LABELS_SCHEMA,
        "addendum_sha256": None,
        "synthesized": f"seeded truth (S3 door; seed {seed}, tag s3-truth:<language>); NOT A READING",
        "truth": truth,
        "known_answer": {"planted": 0, "missed": 0, "stop": False},
        "units": rows,
    }


# ------------------------------------------------------------------------------------------------- score
def x_kind(records: Sequence[Mapping[str, Any]]) -> str:
    kinds = {str(r.get("kind")) for r in records}
    if kinds == {"named"}:
        return "named"
    if kinds == {"generic"}:
        return "generic"
    return "mixed"


def _rate(k: float, n: float) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": MG.rnd(k / n) if n else None}


def score(
    rules: Mapping[str, Any],
    units: Mapping[str, Sequence[Mapping[str, Any]]],
    t1: Mapping[str, Mapping[str, Any]],
    x: Mapping[str, Mapping[str, Any]],
    labels: Mapping[str, Any],
) -> dict[str, Any]:
    from xc2 import score as S

    check(rules)
    if labels.get("schema") != LABELS_SCHEMA:
        raise MG.Refused(f"label file: schema is not {LABELS_SCHEMA!r}")
    seed = MG.boot_seed(rules)
    lab: dict[tuple[str, str], dict[str, Any]] = {}
    for row in labels.get("units") or []:
        k = (str(row["chunk_id"]), str(row["surface"]))
        if k in lab:
            raise MG.Refused("label file: a (chunk, surface) is labelled twice")
        lab[k] = final_label(rules, row.get("reads") or [])
    out: dict[str, Any] = {"by_language": {}}
    maps = (("", "final"), ("_strict", "strict"))
    for lang in sorted(units):
        c: Counter[str] = Counter()
        docs: dict[str, dict[str, list[float]]] = {
            f"{a}{m}": {} for a in ("l3a", "l3b", "l5a", "l5b") for m, _k in maps
        }
        for u in units[lang]:
            cid, doc = u["chunk_id"], str(u["doc_id"])
            t_ents, x_ents = t1.get(cid, {}), x.get(cid, {})
            c["chunks"] += 1
            c["chunks_without_t1"] += cid not in t1
            c["chunks_without_x"] += cid not in x
            for a in docs.values():
                a.setdefault(doc, [0.0, 0.0])
            for s in u["surfaces"]:
                if (cid, s) not in lab:
                    raise MG.Refused(
                        f"label file: a surface of a drawn unit ({lang}) carries no label"
                    )
                fl = lab[(cid, s)]
                c["surfaces"] += 1
                c[f"final_{fl['final']}"] += 1
                c[f"strict_{fl['strict']}"] += 1
                in_t, in_x = s in t_ents, s in x_ents
                k = x_kind(x_ents[s]) if in_x else None
                for m, key in maps:
                    if fl[key] in (UNSURE, UNRESOLVED):
                        continue
                    is_name = fl[key] == NAME
                    if in_t:
                        c[f"t_entries{m}"] += 1
                        c[f"t_not_name{m}"] += not is_name
                        docs[f"l3a{m}"][doc][0] += not is_name
                        docs[f"l3a{m}"][doc][1] += 1
                    if in_x:
                        c[f"x_{k}{m}"] += 1
                        if k == "named":
                            c[f"x_named_not_name{m}"] += not is_name
                            docs[f"l3b{m}"][doc][0] += not is_name
                            docs[f"l3b{m}"][doc][1] += 1
                        elif k == "generic":
                            c[f"x_generic_name{m}"] += is_name
                    if is_name:
                        c[f"names{m}"] += 1
                        c[f"names_listed_t{m}"] += in_t
                        c[f"names_listed_x{m}"] += in_x
                        docs[f"l5a{m}"][doc][0] += in_t
                        docs[f"l5a{m}"][doc][1] += 1
                        docs[f"l5b{m}"][doc][0] += in_x
                        docs[f"l5b{m}"][doc][1] += 1
                if fl["final"] in (UNSURE, UNRESOLVED) or not in_x or k != "named":
                    continue
                c["x_named_by_clause"] += bool(fl["by_clause"])
                types = {str(r.get("coarse_type")) for r in x_ents[s]}
                if fl["type"] != UNRESOLVED:
                    c["type_n"] += 1
                    c["type_agree"] += types == {str(fl["type"])}
        out_l = int(c["final_unsure"]) + int(c["final_UNRESOLVED"])
        blk: dict[str, Any] = {}
        for m, _k in maps:
            l3 = S._boot_ratio_diff(docs[f"l3a{m}"], docs[f"l3b{m}"], 0, 1, seed=seed)
            l5 = S._boot_ratio_diff(docs[f"l5a{m}"], docs[f"l5b{m}"], 0, 1, seed=seed)
            blk[m] = {
                "T_nn": _rate(c[f"t_not_name{m}"], c[f"t_entries{m}"]),
                "FH": _rate(c[f"x_named_not_name{m}"], c[f"x_named{m}"]),
                "LH": _rate(c[f"x_generic_name{m}"], c[f"x_generic{m}"]),
                "NR_T": _rate(c[f"names_listed_t{m}"], c[f"names{m}"]),
                "NR_X": _rate(c[f"names_listed_x{m}"], c[f"names{m}"]),
                "L3_diff": {k: l3[k] for k in ("delta", "lo", "hi", "n_passages")},
                "L5_diff": {k: l5[k] for k in ("delta", "lo", "hi", "n_passages")},
            }
        out["by_language"][lang] = blk[""] | {
            "counts": {k: int(v) for k, v in sorted(c.items())},
            "unresolved_share": MG.rnd(out_l / c["surfaces"]) if c["surfaces"] else None,
            "type_agreement": _rate(c["type_agree"], c["type_n"]),
            "x_named_names_only_by_clause": _rate(c["x_named_by_clause"], c["x_named"]),
            "strict": blk["_strict"]
            | {"note": "the strict map (N only): printed, no act (m12.strict_map_print)"},
            "documents": len(docs["l3a"]),
        }
    ka = labels.get("known_answer") or {}
    out["known_answer"] = {k: ka.get(k) for k in ("planted", "missed", "stop")}
    return out


# ------------------------------------------------------------------------------------------------- CLI
def _write_once(p: Path, obj: Any) -> None:
    if p.exists():
        raise MG.Refused(
            f"{p} exists: m12-draw.json is made ONCE (m7); a second draw needs a D-row"
        )
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xprompt.m12", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw")
    d.add_argument("--manifest", required=True, type=Path)
    d.add_argument("--rules", type=Path, default=MG.RULES_DEFAULT)
    d.add_argument("--out", required=True, type=Path)
    for name in ("synth-labels", "score"):
        p = sub.add_parser(name)
        p.add_argument("--draw", required=True, type=Path)
        p.add_argument("--n", required=True)
        p.add_argument("--t1", required=True, type=Path)
        p.add_argument("--x", required=True, type=Path)
        p.add_argument("--rules", type=Path, default=MG.RULES_DEFAULT)
        p.add_argument("--out", required=True, type=Path)
        if name == "score":
            p.add_argument("--labels", required=True, type=Path)
            p.add_argument("--not-a-reading", action="store_true")
    a = ap.parse_args(argv)
    try:
        rules = MG.load_rules(a.rules)
        if a.cmd == "draw":
            out = draw(rules, a.manifest.resolve(), a.rules.resolve())
            _write_once(a.out, out)
            counts = {
                lang: (b["available"], b["prefix_covering_every_document"])
                for lang, b in out["by_language"].items()
            }
            low = sorted(lang for lang, b in out["by_language"].items() if b["under_chunks_min"])
            print(f"XP-M12-DRAW-OK out={a.out} available,covering-prefix by language={counts}")
            if low:
                print(
                    f"OQ-M12: available chunks under m12.chunks_min_per_language in {low} (one owner line)"
                )
            return 0
        draw_doc = json.loads(a.draw.read_text(encoding="utf-8"))
        if draw_doc.get("schema") != DRAW_SCHEMA:
            raise MG.Refused(f"{a.draw}: schema is not {DRAW_SCHEMA!r}")
        n = parse_n(a.n, sorted(draw_doc.get("by_language") or {}))
        units = pooled_units(
            prefix(draw_doc, n),
            side_entities(a.t1.resolve(), "T1"),
            side_entities(a.x.resolve(), "X"),
        )
        if a.cmd == "synth-labels":
            obj = synth_labels(units)
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(
                json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            print(
                f"XP-M12-SYNTH-LABELS-OK out={a.out} surfaces={len(obj['units'])} (NOT A READING)"
            )
            return 0
        notes = MG.door(rules, a.not_a_reading)
        labels = json.loads(a.labels.read_text(encoding="utf-8"))
        if labels.get("synthesized"):
            if not a.not_a_reading:
                raise MG.Refused("a synthesized label file is NOT A READING: pass --not-a-reading")
            notes.append("NOT A READING: a synthesized label file")
        notes += addendum_door(rules, labels, a.not_a_reading)
        notes += small_n_notes(rules, n)
        out = score(
            rules,
            units,
            side_entities(a.t1.resolve(), "T1"),
            side_entities(a.x.resolve(), "X"),
            labels,
        )
        out |= {
            "schema": M12_SCHEMA,
            "draw_sha256": MG.sha256_file(a.draw),
            "labels_sha256": MG.sha256_file(a.labels),
            "n": n,
            "rules_sha256": MG.rules_sha256(a.rules),
            "notes": notes,
            "of_record": not a.not_a_reading,
            "stamp": "NOT A READING" if a.not_a_reading else "of record",
        }
        MG.write_json(a.out, out)
        print(
            f"XP-M12-SCORE-OK out={a.out} languages={sorted(out['by_language'])} of_record={out['of_record']}"
        )
        for note in notes:
            if note.startswith("OQ-M12"):
                print(note)
        return 0
    except (MG.Refused, OSError, ValueError, KeyError) as e:
        print(f"XP-M12 REFUSED: {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
