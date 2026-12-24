"""Session 114 lane L-KQ row KQ-1 — the KEYWORD-NEED seed draw (PREREG-kq §2; PLAN eval/reports/session-114/lanes/kq/PLAN.txt).

Owner ruling R-114-4 asks for an evaluation of the LLM-keyword leg on its GOAL; this tool draws the SEEDS: one passage of a
translation-family-free document that contains a critical term occurring in exactly ONE document of the corpus AS THE LEG
SEES IT. READ ONLY on km (current_database asserted, statement_timeout 30 s, index-backed or LIMIT-bounded reads); no model,
no embed, no write.

Document eligibility (each reason counted per language, in this order — :func:`eligible_documents`):
  E1 a manifest row, not a deploy marker (oi341x_draw.DEPLOY_MARKER_DOC_ID_PREFIXES), not a scan twin; E2 in no family of the
  committed family map (L-TX TX-1: content ∪ pair_id ∪ scan_of); E3 no same-language document sharing its normalised file
  stem (K6); E4 not a seed document of the en/ru round (``--enru-index``: the two readings of the leg stay disjoint); E5 >= 10
  canon tokens of the LIT / Latin-word kind.
Seed chunks (:func:`seed_pool`): oi341_subject_draw.fetch_seed_chunks (text / table, 400-4000 characters, retrievable,
  extract_eligible), every chunk through oi341_subject_draw.refusal_for (reasons COUNTED), visited in a content-keyed
  shuffled order, at most ``max_seed_chunks`` passing chunks per document.
Critical-term candidates (:func:`candidates`): code / version / acronym (family_census's LIT regex groups) and latin_word (a
  Latin-letter run >= 4 inside a ru / zh chunk); ASCII, length >= 3, CANON document frequency exactly 1 over every eligible km
  document's canon on disk; url (with or without a scheme) and bare numbers are NOT candidates (controller decision D-KQ-4 (b)); at most ``max_terms``
  per chunk, checked in a deterministic order.
Leg-view checks (:func:`leg_check`, the term in its search form 'english' — probe p01): L1 the eligible chunks matching
  plainto_tsquery('english', term) lie in exactly ONE document; L2 the term ALONE through keyword_llm.run_tiered_guarded
  (the leg's statement and guard, top 5) holds the seed chunk. Failures are refused BY NAME.
The draw (:func:`draw_units`): need units per base stratum, document cap 1, a content-keyed document order, a CODE-assigned
  target term class round-robin over the classes the stratum's supply carries (dry class -> the next document's first
  class); twins on the same unit (PREREG-kq §2 table); a SHORT stratum is reported (``short_by``), never refilled from another
  language. qids ret-3001.., need ids need-3001..
Outputs: ``--out-dir`` (COMMITTED, text-free): draw-manifest.json, query-index.jsonl, need-groups.json;
  ``--local-dir`` (must lie under a local-only/ directory — corpus text): seed-pool.jsonl, need-units.jsonl (with the
  candidate TERMS), need-shard.jsonl (the D-NEED-KQ input: seed text + numbered candidates).
Usage: PYTHONPATH=$PWD/src python eval/tools/kq_draw.py --out-dir DIR --local-dir DIR/local-only [--seed 114]
Exit codes: 0 ok, 2 refusal (local dir, marker drawn, database not km / not read only).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi341_subject_draw as base  # noqa: E402
from family_census import _TOKEN_RE, norm_stem  # noqa: E402
from oi341x_draw import DEPLOY_MARKER_DOC_ID_PREFIXES, is_scan_twin  # noqa: E402

CANON = Path("/srv/km/derived/canon")
LANGS = ("en", "ru", "zh", "de")
NON_LATIN = ("ru", "zh")
CLASS_ORDER = ("code", "version", "acronym", "latin_word")
MAX_TERMS_PER_CHUNK = 4
MAX_SEED_CHUNKS_PER_DOC = 3
ORACLE_N = 5
ORACLE_TIMEOUT_MS = 5000
MIN_CANON_TOKENS = 10
DEFAULT_SEED = 114
QID0, NEED0 = 3001, 3001
#: base stratum -> (evidence language, units)
BASE = {"en-ru": ("ru", 36), "en-zh": ("zh", 12), "en-de": ("de", 6), "en-en": ("en", 6)}
#: base stratum -> {unit position: twin pair} (a second question on the SAME unit, written by another lane)
TWINS = {
    "en-ru": {0: "ru-ru", 1: "ru-ru", 2: "ru-ru"},
    "en-zh": {0: "zh-zh", 1: "zh-zh", 2: "zh-zh"},
    "en-en": {0: "ru-en", 1: "ru-en", 2: "ru-en", 3: "zh-en", 4: "zh-en", 5: "zh-en"},
}
ENRU_INDEX = Path("eval/reports/session-113/lanes/pkd/enru/draw/query-index.jsonl")
FAMILY_MAP = Path("eval/packs/retrieval-silver/family-map-v1.json")
#: a Latin-letter WORD: >= 4 letters, not glued to a digit / letter or to identifier punctuation (so never a piece of a
#: code, a path or a domain — those are LIT tokens or dropped urls)
_LATIN_WORD = re.compile(
    r"(?<![A-Za-z0-9._/:@\\-])[A-Za-z]{4,}(?![A-Za-z0-9_/:@\\-])(?![.][A-Za-z0-9])"
)
_VERSION = re.compile(r"v?\d+(?:\.\d+)+", flags=re.IGNORECASE)
#: a scheme-less URL / domain (``example.org``, ``example.org/x``): an identifier the LIT regex files under "ident",
#: counted as url (and therefore dropped, D-KQ-4 (b)) — the name part must end in an alphabetic TLD-like label
_URLISH = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?:/\S*)?")

CheckFn = Callable[[str, str], tuple["str | None", "int | None"]]


# ------------------------------------------------------------------------------------------------ pure functions


def term_class(group: str, tok: str) -> str:
    """The class of a LIT token by its regex group (url / num are filtered out before this is asked)."""
    if group == "caps":
        return "acronym"
    if group == "ident" and _VERSION.fullmatch(tok):
        return "version"
    return "code"


def candidates(text_: str, language: str) -> dict[str, str]:
    """token (as written) -> class, for the ruled classes only; ASCII, length >= 3."""
    out: dict[str, str] = {}
    for m in _TOKEN_RE.finditer(text_):
        if m.lastgroup in ("url", "num"):
            continue
        tok = m.group(0).strip("._/:\\-")
        if m.lastgroup == "ident" and _URLISH.fullmatch(tok):
            continue
        if len(tok) >= 3 and tok.isascii():
            out.setdefault(tok, term_class(str(m.lastgroup), tok))
    if language in NON_LATIN:
        for m in _LATIN_WORD.finditer(text_):
            out.setdefault(m.group(0), "latin_word")
    return out


def canon_keys(text_: str) -> set[str]:
    """The lower-cased canon keys the document-frequency pre-filter counts (every LIT group + Latin words)."""
    keys = set()
    for m in _TOKEN_RE.finditer(text_):
        tok = m.group(0)
        if m.lastgroup == "url":
            tok = re.sub(r"^https?://", "", tok).rstrip(".,;:")
        keys.add(tok.strip("._/:\\-").lower())
    keys |= {m.group(0).lower() for m in _LATIN_WORD.finditer(text_)}
    return keys


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def eligible_documents(
    docs: list[dict[str, Any]],
    manifest: Mapping[str, Mapping[str, Any]],
    *,
    family: Mapping[str, str],
    prior: set[str],
    keys_by_doc: Mapping[str, set[str]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """E1-E5 in order; returns (kept documents, per-language reason counts)."""
    stem_lang = Counter(
        (norm_stem(str(manifest[d["sha256"]]["path"])), d["language"])
        for d in docs
        if d["sha256"] in manifest
    )
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    kept: list[dict[str, Any]] = []
    for d in docs:
        lang, s = str(d["language"]), str(d["sha256"])
        c = counts[lang]
        c["documents"] += 1
        if lang not in LANGS:
            c["other_language"] += 1
        elif s not in manifest:
            c["E1_no_manifest_row"] += 1
        elif str(d["doc_id"])[:8] in DEPLOY_MARKER_DOC_ID_PREFIXES or is_scan_twin(
            dict(manifest[s])
        ):
            c["E1_marker_or_scan_twin"] += 1
        elif s in family:
            c["E2_in_family"] += 1
        elif stem_lang[(norm_stem(str(manifest[s]["path"])), lang)] > 1:
            c["E3_k6_stem_partner"] += 1
        elif s in prior:
            c["E4_enru_round_seed"] += 1
        elif len(keys_by_doc.get(s, ())) < MIN_CANON_TOKENS:
            c["E5_uninformative"] += 1
        else:
            c["eligible_documents"] += 1
            kept.append(d)
    return kept, {k: dict(v) for k, v in sorted(counts.items())}


def seed_pool(
    docs: list[dict[str, Any]],
    chunks_by_doc: Mapping[str, list[dict[str, Any]]],
    manifest: Mapping[str, Mapping[str, Any]],
    df: Mapping[str, int],
    check: CheckFn,
    *,
    seed: int = DEFAULT_SEED,
    max_terms: int = MAX_TERMS_PER_CHUNK,
    max_seed_chunks: int = MAX_SEED_CHUNKS_PER_DOC,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Seed chunks with >= 1 passing critical term; ``check(term, chunk_id)`` -> (refusal reason | None, oracle rank)."""
    legs: dict[str, Counter[str]] = defaultdict(Counter)
    chunk_ref: dict[str, Counter[str]] = defaultdict(Counter)
    per_doc: dict[str, Counter[str]] = defaultdict(Counter)
    seeds: list[dict[str, Any]] = []
    for d in docs:
        lang, s = str(d["language"]), str(d["sha256"])
        order = sorted(
            chunks_by_doc.get(str(d["doc_id"]), []), key=lambda r: (r["seq"], str(r["chunk_id"]))
        )
        _rng(seed, "kq-chunks", s).shuffle(order)  # content-keyed (sha256), never doc_id
        n_seed = 0
        for ch in order:
            if n_seed >= max_seed_chunks:
                break
            reason = base.refusal_for(
                dict(d), dict(ch), dict(manifest), visual=False, languages=LANGS
            )
            if reason is not None:
                chunk_ref[lang][reason] += 1
                continue
            cands = [
                (t, k)
                for t, k in candidates(str(ch["text"]), lang).items()
                if df.get(t.lower()) == 1
            ]
            if not cands:
                continue
            per_doc[lang]["chunks_with_candidate"] += 1
            cands.sort(
                key=lambda tk: (
                    CLASS_ORDER.index(tk[1]),
                    hashlib.sha256(tk[0].encode()).hexdigest(),
                )
            )
            passing = []
            for tok, klass in cands[:max_terms]:
                legs[lang]["checked"] += 1
                refusal, rank = check(tok, str(ch["chunk_id"]))
                if refusal is not None:
                    legs[lang][refusal] += 1
                    continue
                legs[lang]["pass"] += 1
                passing.append({"term": tok, "class": klass, "oracle_rank": rank})
            if passing:
                n_seed += 1
                seeds.append(
                    {
                        "sha256": s,
                        "doc_id": str(d["doc_id"]),
                        "doc": str(manifest[s]["path"]),
                        "language": lang,
                        "chunk_id": str(ch["chunk_id"]),
                        "seq": ch["seq"],
                        "text": ch["text"],
                        "terms": passing,
                    }
                )
        per_doc[lang]["documents_with_seed"] += int(n_seed > 0)
    stats = {
        "leg_checks_by_language": {k: dict(v) for k, v in sorted(legs.items())},
        "chunk_refusals_by_language": {k: dict(v) for k, v in sorted(chunk_ref.items())},
        "seed_documents_by_language": {k: dict(v) for k, v in sorted(per_doc.items())},
        "passing_terms_by_class": {
            lang: dict(
                Counter(t["class"] for x in seeds if x["language"] == lang for t in x["terms"])
            )
            for lang in sorted({x["language"] for x in seeds})
        },
    }
    return seeds, stats


def draw_units(
    seed: int, seeds: list[dict[str, Any]], classes: tuple[str, ...] = CLASS_ORDER
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """(query index rows, need-unit rows, per-stratum stats) — order-free in ``seeds`` (sorted by content keys)."""
    by_doc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in sorted(seeds, key=lambda x: (x["sha256"], x["chunk_id"])):
        terms = [t for t in s["terms"] if t["class"] in classes]
        if terms:
            by_doc[s["sha256"]].append({**s, "terms": terms})
    units: list[dict[str, Any]] = []
    stats: dict[str, Any] = {}
    for stratum, (lang, want) in BASE.items():
        docs = sorted(sha for sha, ss in by_doc.items() if ss[0]["language"] == lang)
        _rng(seed, stratum, "docs").shuffle(docs)
        pick = {sha: _rng(seed, stratum, sha).choice(by_doc[sha]) for sha in docs}
        supply = Counter(t["class"] for sha in docs for t in pick[sha]["terms"])
        present = [c for c in classes if supply[c]]
        used: set[str] = set()
        got: list[dict[str, Any]] = []
        k = 0
        while len(got) < want and len(used) < len(docs):
            target = present[k % len(present)]
            k += 1
            sha = next(
                (
                    d
                    for d in docs
                    if d not in used and any(t["class"] == target for t in pick[d]["terms"])
                ),
                None,
            )
            cls = target
            if sha is None:  # the class ran dry: the next unused document, its first class in order
                sha = next(d for d in docs if d not in used)
                cls = min((t["class"] for t in pick[sha]["terms"]), key=classes.index)
            used.add(sha)
            u = pick[sha]
            got.append(
                {
                    **u,
                    "stratum": stratum,
                    "term_class": cls,
                    "candidates": [t["term"] for t in u["terms"] if t["class"] == cls],
                }
            )
        stats[stratum] = {
            "want": want,
            "drawn": len(got),
            "short_by": want - len(got),
            "documents_available": len(docs),
            "class_terms_on_picked_chunks": dict(sorted(supply.items())),
            "class_drawn": dict(sorted(Counter(u["term_class"] for u in got).items())),
        }
        for pos, u in enumerate(got):
            units.append({**u, "stratum_position": pos})
    index: list[dict[str, Any]] = []
    needs: list[dict[str, Any]] = []
    q = QID0
    for n, u in enumerate(units):
        need_id = f"need-{NEED0 + n}"
        twin = TWINS.get(u["stratum"], {}).get(u["stratum_position"])
        qids = []
        for pair in [u["stratum"], *([twin] if twin else [])]:
            index.append(
                {
                    "qid": f"ret-{q}",
                    "need_id": need_id,
                    "pair": pair,
                    "query_language": pair.split("-")[0],
                    "stratum": u["stratum"],
                    "stratum_position": u["stratum_position"],
                    "sha256": u["sha256"],
                    "chunk_id": u["chunk_id"],
                    "doc_language": u["language"],
                    "term_class": u["term_class"],
                    "n_candidates": len(u["candidates"]),
                }
            )
            qids.append(f"ret-{q}")
            q += 1
        needs.append(
            {
                "need_id": need_id,
                "qids": qids,
                "question_languages": [
                    p.split("-")[0] for p in [u["stratum"], *([twin] if twin else [])]
                ],
                "stratum": u["stratum"],
                "sha256": u["sha256"],
                "doc": u.get("doc"),
                "doc_language": u["language"],
                "seed_chunk_id": u["chunk_id"],
                "term_class": u["term_class"],
                "candidates": u["candidates"],
                "text": u.get("text"),
            }
        )
    return index, needs, stats


def need_shard_rows(needs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The D-NEED-KQ input (corpus text — local-only): seed text + NUMBERED candidates (the lane answers by index)."""
    return [
        {
            "need_id": n["need_id"],
            "doc": n["doc"],
            "seed_chunk_id": n["seed_chunk_id"],
            "text": n["text"],
            "term_class": n["term_class"],
            "candidates": [{"index": i, "term": t} for i, t in enumerate(n["candidates"])],
        }
        for n in needs
    ]


def local_refusal(path: Path) -> str | None:
    return (
        None
        if "local-only" in path.parts
        else f"--local-dir {path} must lie under a local-only/ directory"
    )


# ------------------------------------------------------------------------------------------------ database


def leg_check_fn(conn: Any) -> CheckFn:
    """L1 + L2 on a READ ONLY connection (the caller asserts it)."""
    from sqlalchemy import text

    from km.retrieval.keyword_llm import Term, run_tiered_guarded

    def check(term: str, chunk_id: str) -> tuple[str | None, int | None]:
        ids = conn.execute(
            text(
                "SELECT DISTINCT c.doc_id FROM km.chunks c JOIN km.documents d USING (doc_id)"
                " WHERE c.tsv @@ plainto_tsquery('english', :t) AND c.retrievable"
                " AND d.status IN ('active','degraded') LIMIT 2"
            ),
            {"t": term},
        ).all()
        if not ids:
            return "L1_no_candidate_row", None
        if len(ids) > 1:
            return "L1_leg_df_gt_1", None
        res, fail = run_tiered_guarded(
            conn, [Term(0, "english", term)], ORACLE_N, ORACLE_TIMEOUT_MS
        )
        if res is None:
            return f"L2_oracle_failed:{fail}", None
        top = [str(r["chunk_id"]) for r in res.rows]
        if chunk_id not in top:
            return "L2_oracle_miss_seed_chunk", None
        return None, top.index(chunk_id) + 1

    return check


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    body = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    path.write_text(body, encoding="utf-8")
    return hashlib.sha256(body.encode()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    ap.add_argument("--family-map", type=Path, default=FAMILY_MAP)
    ap.add_argument("--enru-index", type=Path, default=ENRU_INDEX)
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--expect-db", default="km")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--local-dir", type=Path, required=True)
    a = ap.parse_args(argv)
    ref = local_refusal(a.local_dir)
    if ref:
        print(f"REFUSED: {ref}", file=sys.stderr)
        return 2
    from sqlalchemy import text

    manifest = base.load_manifest(a.manifest)
    family = json.loads(a.family_map.read_text(encoding="utf-8"))
    prior = {json.loads(x)["sha256"] for x in a.enru_index.read_text().splitlines() if x.strip()}
    engine = base._engine(str(a.dsn))
    fingerprint = base.substrate_fingerprint(engine)
    docs = base.fetch_documents(engine)
    keys_by_doc = {
        str(d["sha256"]): canon_keys((CANON / f"{d['sha256']}.txt").read_text(errors="replace"))
        for d in docs
        if (CANON / f"{d['sha256']}.txt").exists()
    }
    df = Counter(k for ks in keys_by_doc.values() for k in ks)
    kept, elig = eligible_documents(
        docs, manifest, family=family, prior=prior, keys_by_doc=keys_by_doc
    )
    chunks = base.fetch_seed_chunks(engine, [str(d["doc_id"]) for d in kept], visual=False)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        db = conn.execute(
            text("SELECT current_database(), current_setting('transaction_read_only')")
        ).one()
        if tuple(db) != (a.expect_db, "on"):
            print(
                f"REFUSED: database {tuple(db)} is not ({a.expect_db!r}, read only)",
                file=sys.stderr,
            )
            return 2
        seeds, pool_stats = seed_pool(kept, chunks, manifest, df, leg_check_fn(conn), seed=a.seed)
        conn.rollback()
    index, needs, stats = draw_units(a.seed, seeds)
    if base.assert_no_markers(engine, [n["seed_chunk_id"] for n in needs]):
        print("ASSERTION FAILED: graphic_dropped seed drawn", file=sys.stderr)
        return 2
    a.out_dir.mkdir(parents=True, exist_ok=True)
    a.local_dir.mkdir(parents=True, exist_ok=True)
    local = {
        "seed-pool.jsonl": _write_jsonl(a.local_dir / "seed-pool.jsonl", seeds),
        "need-units.jsonl": _write_jsonl(a.local_dir / "need-units.jsonl", needs),
        "need-shard.jsonl": _write_jsonl(a.local_dir / "need-shard.jsonl", need_shard_rows(needs)),
    }
    committed = {
        "query-index.jsonl": _write_jsonl(a.out_dir / "query-index.jsonl", index),
    }
    groups = {n["need_id"]: n["qids"] for n in needs}
    (a.out_dir / "need-groups.json").write_text(json.dumps(groups, indent=1, sort_keys=True) + "\n")
    manifest_out = {
        "tool": "eval/tools/kq_draw.py",
        "prereg": "eval/packs/retrieval-silver/PREREG-kq.md §2",
        "trust_label": "fable-silver-real",
        "seed": a.seed,
        "classes": list(CLASS_ORDER),
        "base_strata": {k: {"evidence_language": v[0], "units": v[1]} for k, v in BASE.items()},
        "twins": {k: {str(p): t for p, t in v.items()} for k, v in TWINS.items()},
        "inputs_sha256": {
            "manifest": hashlib.sha256(a.manifest.read_bytes()).hexdigest(),
            "family_map": hashlib.sha256(a.family_map.read_bytes()).hexdigest(),
            "enru_index": hashlib.sha256(a.enru_index.read_bytes()).hexdigest(),
        },
        "canon_documents_read": len(keys_by_doc),
        "eligibility_by_language": elig,
        **pool_stats,
        "strata": stats,
        "units": len(needs),
        "questions": len(index),
        "questions_by_pair": dict(sorted(Counter(r["pair"] for r in index).items())),
        "committed_sha256": committed,
        "local_only_sha256": local,
        "substrate_fingerprint": {
            k: fingerprint.get(k) for k in ("documents_eligible", "eligible_chunks")
        },
        "substrate_max_audit_id_not_compared": fingerprint.get("max_audit_id"),
        "generated_utc": datetime.now(UTC).isoformat(),
    }
    (a.out_dir / "draw-manifest.json").write_text(
        json.dumps(manifest_out, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "units": len(needs),
                "questions": len(index),
                "short": {k: v["short_by"] for k, v in stats.items()},
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
