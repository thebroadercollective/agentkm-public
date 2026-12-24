"""W1 FM-G — the T1 matcher's OWN calibration pack: synthetic gold <-> extractor, policy G (PREREG-w1-matcher revision 3
§2; OI-686 D1 Track B step B1; eval/reports/session-131/d1p/PLAN-r7.txt section 7; eval/reports/session-117/lanes/r1/
PLAN.txt row R1.2 (c)). Reached through ``draw.py --g-pack <predictions.jsonl> --out <dir>``.

Sources (both committed, store-independent):
  * the synthetic extraction gold at content_hash G_GOLD_HASH (cells en / ru / zh; "mixed" is not a cell and is never
    drawn), read from the FROZEN copy G_GOLD_ROOT (eval/gold/frozen/extraction-9720f025/, byte-identical to
    eval/gold/extraction at that hash) since the 2026-11-17 revision note PREREG-w1-matcher-r3-REVNOTE-20261117.txt:
    the live suite moved on (the Farsi pack promoted, session 142 lane P3SUITE) and the draw keeps the bytes r3
    registered; the corpus documents are the live eval/corpus (G_CORPUS_ROOT), whose en / ru / zh rows did not move;
  * the FM-G predictions: lane D's 1,428 raw d1/suite emissions re-staged through extract_chunks at HEAD with
    [extraction].support_judge forced "off" (a replay cannot answer a judge call) — the file pinned by
    G_PREDICTIONS_SHA256. With ``records`` given, the draw RE-RUNS that restage (:func:`restage_lines`, the same replay)
    on the code it runs at and REFUSES unless the bytes are identical (the staging code is an input of the instrument).

Rule (pinned; every step deterministic, no RNG except the canaries' seeded one):
  * unit = ONE gold claim (pid, gold index); a candidate = (that gold claim, a re-staged pred of ANY rep) whose quote
    anchors OVERLAP in the passage — sides built exactly as the read builds them (``scoring.side``: entity / attribute /
    value_raw / quote, the quote located in the passage text), so a pair's stratum IS the read's tiers-1-2 verdict;
    state = km.claims.fact_match.match_pair under the SHIPPED policy G, no embedder (an unpinned band abstains);
  * at most ONE pair per unit, at most ONE pair per passage per stratum; fill order NO_MATCH, UNDECIDED, MATCH (scarcest
    first); units visited in (number of states the unit can fill, pid, gold index) order; within a unit and stratum the
    candidate with the smallest sha256("<seed>|<pid>|<gold index>|<rep>|<pred index>") is taken;
  * the result is a CENSUS (the gold cannot supply a quota); the per-language counts must equal G_CENSUS or the draw
    REFUSES before writing anything;
  * G_CANARIES canaries per language through draw.canaries (identical copies = SAME; foreign-document value corruptions
    of MATCH pairs = DIFFERENT), seeded random.Random(seed);
  * every pair split = "heldout" (no dev half: no band is fitted for G in revision 3).
Outputs: draw.write's shape (pairs.jsonl, chunks.jsonl = the gold passages, chunk-docs.jsonl = gold doc keys,
label-input shards, draw-manifest.json, SHA256SUMS.txt); every path in the manifest is repo-relative so the bytes do
not depend on the checkout. Zero model calls; no DB.
"""

from __future__ import annotations

import hashlib
import json
import random
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fact_match_c0 import draw as d
from fact_match_c0 import report_only, scoring
from km.claims import fact_match as fm

REPO = d.REPO
G_SEED = 136
G_LANGS = ("en", "ru", "zh")
G_CANARIES = 10
G_FILL_ORDER = ("NO_MATCH", "UNDECIDED", "MATCH")
G_GOLD_HASH = "9720f0256bc4e9cc61ac029a2fe0bb3725f5afa2b70f7f015f41799de2be75f7"
#: the gold root the draw (and t1_w1_rescore.load_gold) reads: the frozen copy of the suite at G_GOLD_HASH (revision
#: note 2026-11-17; the live eval/gold/extraction no longer has that hash). load_suite re-verifies the hash.
G_GOLD_ROOT = REPO / "eval/gold/frozen/extraction-9720f025"
#: passed explicitly: runner.corpus_root_for(G_GOLD_ROOT) would find no sibling corpus and drop the corpus checks
G_CORPUS_ROOT = REPO / "eval/corpus"
G_PREDICTIONS_SHA256 = "616af61481b31f4542b0334a0b0cc03d835f558a4d29cf257e53bb84addfcf08"
G_RECORDS_SHA256 = "447de00875c398f891fea75cef8f3455fc3849f1b69135fadd4d6e450c46540a"
G_PREDICTIONS = REPO / "eval/reports/session-136/lanes/trackb/run/fmg-predictions-head.jsonl"
G_RECORDS = REPO / "eval/reports/session-108/lanes/d/d1/suite/records.jsonl"
#: PREREG r3 §1's module pin (pins.py): the draw REFUSES unless the running instrument files equal it
G_MODULE_PIN = REPO / "eval/packs/fact-match/module-pin-r3.json"
#: the census the rule yields on the pinned sources at the shipped matcher (revision 3 §2; a moved count REFUSES)
G_CENSUS: dict[str, dict[str, int]] = {
    "en": {"MATCH": 159, "UNDECIDED": 39, "NO_MATCH": 8},
    "ru": {"MATCH": 117, "UNDECIDED": 36, "NO_MATCH": 5},
    "zh": {"MATCH": 53, "UNDECIDED": 28, "NO_MATCH": 3},
}
_FIELDS = (
    "entity_surface",
    "attribute_surface",
    "value_raw",
    "modality",
    "quote",
    "char_start",
    "char_end",
)
_MODULES = (
    "src/km/claims/fact_match.py",
    "src/km/claims/fact_match_arms.py",
    "src/km/claims/data/fact_match/policy.toml",
    "src/km/claims/data/fact_match/qualifiers.toml",
    "src/km/claims/extract.py",
    "eval/tools/fact_match_c0/draw_g.py",
)


def _rel(p: Path) -> str:
    p = Path(p).resolve()
    return str(p.relative_to(REPO)) if p.is_relative_to(REPO) else str(p)


def _gold() -> Any:
    from km.evalx.goldset import load_suite

    return load_suite(G_GOLD_ROOT, "extraction", corpus_root=G_CORPUS_ROOT)


# ------------------------------------------------------------------------------ the restage (replay, no model)


def restage_lines(record_lines: Iterable[str]) -> str:
    """Lane D's recorded generations re-staged through extract_chunks on THIS code, [extraction].support_judge forced
    "off": the exact bytes of the FM-G predictions file (one sorted-key JSON line per record). A replay LLM returns the
    recorded text; nothing reaches a model."""
    import km.claims.extract as ex
    from km.common.config import load_config

    items = {it.id: it for it in _gold().items}
    cfg = load_config().toml
    cfg = {
        **cfg,
        "extraction": {**cfg["extraction"], "support_judge": "off", "unworded_denials": "off"},
    }

    class _Replay:
        def __init__(self, text: str) -> None:
            self.text = text
            self.last_endpoint = None
            self.n = 0

        def generate_verbose(self, messages: Any, **kw: Any) -> tuple[str, str, None]:  # noqa: ARG002
            self.n += 1
            if self.n > 1:
                raise d.DrawRefused(
                    "restage: a second call on one record (a non-extract call reached the replay)"
                )
            return self.text, "stop", None

    out: list[str] = []
    for line in record_lines:
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("error") or not rec.get("calls"):
            continue
        it = items[rec["pid"]]
        chunk = {
            "id": "0",
            "chunk_id": uuid.uuid4(),
            "language": it.language,
            "section": "",
            "text": it.text,
            "char_start": 0,
            "char_end": len(it.text),
            "kind": "text",
            "token_count": None,
        }
        payloads, _ = ex.extract_chunks(
            _Replay(rec["calls"][0]["text"]),
            cfg,
            [chunk],
            known_attributes=[],
            known_concepts=None,
            canon_text=it.text,
        )
        pl = payloads.get(chunk["chunk_id"]) or {"claims": []}
        row = {
            "pid": rec["pid"],
            "rep": rec["rep"],
            "arm": rec["arm"],
            "language": it.language,
            "source_type": it.source_type,
            "claims": [
                {**{k: c.get(k) for k in _FIELDS}, "value_type": c.get("value_type")}
                for c in pl.get("claims", [])
            ],
        }
        out.append(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return "".join(out)


# ------------------------------------------------------------------------------ candidates + census


def _gold_row(c: Any, rid: str) -> dict:
    return {
        "id": rid,
        "entity": c.entity_surface or "",
        "attribute": c.attribute_surface or "",
        "value_raw": c.value_raw or "",
        "quote": c.span.quote or "",
        "producer": "gold",
    }


def _pred_row(c: dict, rid: str) -> dict:
    return {
        "id": rid,
        "entity": c.get("entity_surface") or "",
        "attribute": c.get("attribute_surface") or "",
        "value_raw": c.get("value_raw") or "",
        "quote": c.get("quote") or "",
        "producer": "extractor",
    }


def g_candidates(
    gold_items: Sequence[Any], preds: dict[str, list[tuple[int, list[dict]]]], seed: int
) -> dict[tuple[str, int], dict[str, tuple[str, d.Candidate]]]:
    """unit -> stratum -> (pick key, the candidate with the smallest pick key in that stratum)."""
    pol = fm.load_policies()["G"]
    best: dict[tuple[str, int], dict[str, tuple[str, d.Candidate]]] = defaultdict(dict)
    for it in gold_items:
        if it.language not in G_LANGS:
            continue
        for gi, gc in enumerate(it.claims):
            a = _gold_row(gc, f"gold:{it.id}:{gi}")
            sa = scoring.side(a)
            for rep, claims in preds.get(it.id, []):
                for pi, pc in enumerate(claims):
                    b = _pred_row(pc, f"pred:{it.id}:r{rep}:{pi}")
                    sb = scoring.side(b)
                    if fm.anchor_state(sa, sb, it.text) != "overlap":
                        continue  # anchor-fail pairs are never drawn
                    v = fm.match_pair(sa, sb, policy=pol, text=it.text)
                    key = hashlib.sha256(f"{seed}|{it.id}|{gi}|{rep}|{pi}".encode()).hexdigest()
                    cur = best[(it.id, gi)].get(v.verdict)
                    if cur is not None and cur[0] <= key:
                        continue
                    best[(it.id, gi)][v.verdict] = (
                        key,
                        d.Candidate(
                            unit_id=f"{it.id}#{gi}",
                            split_unit=f"passage:{it.id}",
                            chunk_id=it.id,
                            stratum=v.verdict,
                            row_a=a,
                            row_b=b,
                            source="fm-g-r3",
                            extra={
                                "rep": rep,
                                "pred_index": pi,
                                "state": {
                                    "anchor": v.anchor,
                                    "value": v.value,
                                    "entity": v.entity,
                                    "decided_by": v.decided_by,
                                },
                            },
                        ),
                    )
    return best


def allocate_census(
    best: dict[tuple[str, int], dict[str, tuple[str, d.Candidate]]],
    units: Sequence[tuple[str, int]],
) -> list[tuple[d.Candidate, int]]:
    """The pinned greedy census over ``units`` (one language): returns (candidate, pool units of its stratum)."""
    order = sorted(units, key=lambda u: (len(best.get(u, {})), u))
    pool = {s: sum(1 for u in units if s in best.get(u, {})) for s in G_FILL_ORDER}
    used: set[tuple[str, int]] = set()
    out: list[tuple[d.Candidate, int]] = []
    for s in G_FILL_ORDER:
        taken: set[str] = set()
        for u in order:
            if u in used or s not in best.get(u, {}) or u[0] in taken:
                continue
            used.add(u)
            taken.add(u[0])
            out.append((best[u][s][1], pool[s]))
    return out


# ------------------------------------------------------------------------------ the draw


def run_g(
    out_dir: Path,
    predictions: Path = G_PREDICTIONS,
    *,
    records: Path | None = G_RECORDS,
    records_sha256: str = G_RECORDS_SHA256,
    seed: int = G_SEED,
    census: dict[str, dict[str, int]] | None = None,
    canaries_per_cell: int = G_CANARIES,
    module_pin: Path | None = G_MODULE_PIN,
) -> dict:
    """The FM-G draw. ``records=None`` is a DRY RUN (no restage re-check; the manifest says so) — the pack of record is
    drawn WITH the restage at the tagged commit. Every refusal fires before anything is written."""
    want = census if census is not None else G_CENSUS
    if module_pin is not None:
        from fact_match_c0 import calib, pins

        try:
            pins.check_module_pin(Path(module_pin))
        except calib.CalibError as e:
            raise d.DrawRefused(str(e)) from e
    pred_sha = hashlib.sha256(Path(predictions).read_bytes()).hexdigest()
    if pred_sha != G_PREDICTIONS_SHA256:
        raise d.DrawRefused(f"predictions sha256 {pred_sha} != pinned {G_PREDICTIONS_SHA256}")
    gold = _gold()
    if gold.manifest.content_hash != G_GOLD_HASH:
        raise d.DrawRefused(
            f"gold content_hash {gold.manifest.content_hash} != pinned {G_GOLD_HASH}"
        )
    restage: dict[str, Any] = {
        "ran": False,
        "why": "dry run (records=None): NOT the pack of record",
    }
    if records is not None:
        rec_bytes = Path(records).read_bytes()
        rsha = hashlib.sha256(rec_bytes).hexdigest()
        if rsha != records_sha256:
            raise d.DrawRefused(f"records sha256 {rsha} != pinned {records_sha256}")
        got = restage_lines(rec_bytes.decode("utf-8").splitlines()).encode("utf-8")
        gsha = hashlib.sha256(got).hexdigest()
        if gsha != pred_sha:
            raise d.DrawRefused(
                f"restage at this commit gives predictions sha256 {gsha} != the pinned {pred_sha}"
            )
        restage = {
            "ran": True,
            "records": _rel(Path(records)),
            "records_sha256": rsha,
            "equal": True,
        }

    preds: dict[str, list[tuple[int, list[dict]]]] = defaultdict(list)
    for ln in Path(predictions).read_text(encoding="utf-8").splitlines():
        r = json.loads(ln)
        preds[r["pid"]].append((int(r["rep"]), r["claims"]))
    items = [it for it in gold.items if it.language in G_LANGS]
    best = g_candidates(items, preds, seed)
    rng = random.Random(seed)
    chunks = {it.id: it.text for it in items}
    doc_of = {it.id: str(it.doc) for it in items}
    pairs: list[d.Pair] = []
    got_census: dict[str, dict[str, int]] = {}
    cells: dict[str, dict] = {}
    for lang in G_LANGS:
        cell = f"FM-G/{lang}"
        units = [(it.id, gi) for it in items if it.language == lang for gi in range(len(it.claims))]
        picked = allocate_census(best, units)
        got_census[lang] = {s: sum(1 for c, _ in picked if c.stratum == s) for s in G_FILL_ORDER}
        ps = d.make_pairs(cell, "fact_match", "G", lang, picked, split="heldout")
        pool: list[tuple[str, fm.Side]] = [
            (str(it.doc), scoring.side(_gold_row(gc, f"gold:{it.id}:{gi}")))
            for it in items
            if it.language == lang
            for gi, gc in enumerate(it.claims)
        ]
        ps += d.canaries(cell, ps, pool, doc_of, "value", rng, k=canaries_per_cell)
        # R-136-27 (owner, option B): stamp the registered report-only class AFTER the canaries (a canary is never one)
        for p in ps:
            if report_only.is_report_only(asdict(p)):
                p.extra = {**p.extra, "report_only": report_only.RULE_ID}
        pairs += ps
        cells[cell] = {
            "gold_units": len(units),
            "units_with_a_candidate": sum(1 for u in units if best.get(u)),
            "pool_units_by_stratum": {
                s: sum(1 for u in units if s in best.get(u, {})) for s in G_FILL_ORDER
            },
            "drawn": dict(sorted(Counter(p.stratum for p in ps).items())),
        }
    if got_census != {k: dict(v) for k, v in want.items()}:
        raise d.DrawRefused(f"census {got_census} != pinned {want}")
    if any(p.split != "heldout" for p in pairs):
        raise d.DrawRefused("FM-G: a non-held-out pair was drawn")
    pol = fm.load_policies()["G"]
    manifest: dict[str, Any] = {
        "fm_g": True,
        "all_heldout": True,
        "prereg": "eval/packs/fact-match/PREREG-w1-matcher-r3.txt",
        "bars": "eval/packs/fact-match/bars-r3-fmg.toml",
        "seed": seed,
        "census": got_census,
        "fill_order": list(G_FILL_ORDER),
        "pick_rule": 'smallest sha256("<seed>|<pid>|<gold index>|<rep>|<pred index>") per unit and stratum',
        "canaries_per_cell": canaries_per_cell,
        "policy_G_sha": pol.sha256,
        "module_sha": {p: d._sha(REPO / p) for p in _MODULES},
        "sources": {
            "gold_content_hash": gold.manifest.content_hash,
            "predictions": _rel(Path(predictions)),
            "predictions_sha256": pred_sha,
            "module_pin": _rel(Path(module_pin)) if module_pin is not None else None,
        },
        "restage_check": restage,
        "cells": cells,
        "refusals": {},
        "report_only": report_only.manifest_record([asdict(p) for p in pairs]),
        "split_rule": "every pair heldout (revision 3: no dev half)",
    }
    if Path(out_dir).exists() and any(Path(out_dir).iterdir()):
        raise d.DrawRefused(f"{out_dir} exists and is not empty (the draw never overwrites a pack)")
    d.write(
        Path(out_dir),
        pairs,
        chunks,
        manifest,
        doc_of=doc_of,
        doc_kind=dict.fromkeys(chunks, "gold_doc"),
        seed=seed,
    )
    return manifest
