"""Session 114 lane L-TX row TX-1 — the CONTENT-based translation / duplicate FAMILY census of the km corpus
(owner ruling R-114-4, lane rule 25). Promoted from the lane's probes p01-p04 (eval/reports/session-114/lanes/tx/probes/).

A family = documents that carry the same content: TRANSLATIONS (cross-language) and same-language DUPLICATES (re-saves,
other renderings, scans). The census never trusts file names; the manifest's own truth (pair_id, scan_of) is UNIONED in
where it exists, because the content stage cannot see OCR'd scans reliably.

Stage 1 (candidates, DB-free): language-independent tokens (LIT — URLs, dotted/slashed identifiers and versions, numbers
  of >= 2 digits, ALLCAPS acronyms, letter+digit codes; ASCII by construction) of each document's canonical text on disk,
  3-token shingles, boilerplate (a shingle in > DF_CAP documents) removed; containment c = shared / min(|A|, |B|).
  Candidate: c >= CAND_C and shared >= CAND_SHARED, plus every manifest-known pair.
Stage 3 (verification): chunk-embedding alignment — for up to SAMPLE evenly spaced chunks of A the max cosine against
  B's chunks; frac@θ = share >= θ; a pair reads the MIN over both directions.
Edge rule (``edge_kind``):
  cross-language -> "translation" if frac_min@0.75 >= XL_MIN. Comparable (independently written same-subject) articles
    also reach this band — INCLUDED by design (plan decision D-2 (a): a passage whose information the baseline already
    holds in another article is not new information either); the cross-language negative floor therefore sits inside
    the gap for comparables and is reported as such (review r1 MINOR 1).
  same-language  -> "duplicate" if frac_min@0.90 >= SL_MIN, or (D-3, cross-format) c >= SL2_C and
    frac_min@0.80 >= SL2_MIN, or (D-3, LIT-only rendering copy: an OCR'd scan whose chunks do not align) c >= SL3_C and
    shared >= SL3_SHARED and size ratio >= SL3_RATIO. Both D-3 branches were SET on this census's known sets (not
    pre-registered); their known-worse is the same-series sibling set (2,333 pairs) plus every same-language candidate
    that is not a manifest-known copy (review r1 MINOR 5; margins in the meta).
Families = connected components over content edges ∪ manifest pair_id ∪ manifest scan_of (unique basename).

OI-201 method: km.documents ONE LIMIT-bounded SELECT; km.chunks ONLY by doc_id via chunks_doc_id_seq_key, LIMIT CAP+1
per document (the +1 records whether the cap was reached — review NIT 2), embedding cast to real[], no ORDER BY / GROUP
BY on a vector; BEGIN READ ONLY + statement_timeout 30 s, asserted. No model.
Outputs: ``--out`` the FLAT map {doc sha256: family id} (lane L-RD's ``--family-map`` format; only documents in a family),
``--meta`` {method, thresholds, per-document kind/language, unjoinable_by_content, validation}; ``--local`` scored pairs
(sha pairs + scores; local-only).
Usage: python eval/tools/family_census.py --out MAP.json --meta META.json --local SCORED.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np

K = 3
DF_CAP = 20
CAND_C, CAND_SHARED = 0.05, 10
SAMPLE, CAP = 60, 600
XL_THETA, XL_MIN = 0.75, 0.5
SL_THETA, SL_MIN = 0.90, 0.8
SL2_THETA, SL2_C, SL2_MIN = 0.80, 0.6, 0.6
# D-3 branch 3 (LIT-only cross-rendering copy: an OCR'd scan / other format whose chunk boundaries do not align):
# c >= SL3_C AND shared >= SL3_SHARED AND size ratio min/max shingles >= SL3_RATIO (a small page CONTAINED in a big one fails)
SL3_C, SL3_SHARED, SL3_RATIO = 0.7, 50, 0.5
# v1.1 (D-7 F: the labeller found 3 of 3 different-family >= 0.90 passage pairs to be copies — all through one small page
# that REPRODUCES part of a big guide): a same-language "contained" edge — c >= SL4_C over the smaller set, shared >=
# SL4_SHARED, and >= SL4_FRAC of the SMALLER document's chunks align into the bigger at SL4_THETA = 0.80 (the passage
# level D-7 validated) (the min-both rule of v1
# rejects containment by design). Family members joined this way only merge ALIGNED passages under family_passage.
SL4_C, SL4_SHARED, SL4_FRAC, SL4_THETA = 0.9, 50, 0.5, 0.80
MIN_SHINGLES = (
    10  # below this a document is UNJOINABLE BY CONTENT (the map says so; never "no family")
)
THETAS = (XL_THETA, SL2_THETA, SL_THETA)
CANON = Path("/srv/km/derived/canon")

_TOKEN_RE = re.compile(
    r"""
    (?P<url>https?://[^\s<>"'\)\]]+)
  | (?P<ident>[A-Za-z0-9]+(?:[._/:\\-][A-Za-z0-9]+)+)
  | (?P<num>\d{2,})
  | (?P<caps>\b[A-Z][A-Z0-9]{1,}\b)
  | (?P<alnum>\b(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{2,}\b)
    """,
    re.VERBOSE,
)
_LANG = r"(?:en|zh|zh-cn|zh_cn|zh-tw|ru|de|es|pt|it|fr|ja|ko|uk|tr|ar|pt-br)"


# ---------------------------------------------------------------------------
# pure functions (unit-tested)
# ---------------------------------------------------------------------------


def lit_tokens(text: str) -> list[str]:
    """Ordered language-independent tokens (NFKC, lowercased; URL scheme dropped)."""
    out: list[str] = []
    for m in _TOKEN_RE.finditer(unicodedata.normalize("NFKC", text)):
        tok = m.group(0).lower()
        if m.lastgroup == "url":
            tok = re.sub(r"^https?://", "", tok).rstrip(".,;:")
        else:
            tok = tok.strip("._/:\\-")
        if tok:
            out.append(tok)
    return out


def shingles(tokens: list[str], k: int = K) -> set[str]:
    return {
        hashlib.blake2b("\x1f".join(tokens[i : i + k]).encode(), digest_size=8).hexdigest()
        for i in range(len(tokens) - k + 1)
    }


def containment(a: set[str], b: set[str]) -> tuple[float, int]:
    if not a or not b:
        return 0.0, 0
    s = len(a & b)
    return s / min(len(a), len(b)), s


def frac_aligned(a: np.ndarray, b: np.ndarray, theta: float, sample: int = SAMPLE) -> float | None:
    """Share of up to ``sample`` evenly spaced rows of ``a`` (unit vectors) whose max cosine against ``b`` >= theta."""
    if len(a) == 0 or len(b) == 0:
        return None
    pick = np.linspace(0, len(a) - 1, num=min(sample, len(a))).round().astype(int)
    return float(((a[pick] @ b.T).max(axis=1) >= theta).mean())


def frac_min(a: np.ndarray, b: np.ndarray, theta: float) -> float | None:
    x, y = frac_aligned(a, b, theta), frac_aligned(b, a, theta)
    return None if x is None or y is None else min(x, y)


def edge_kind(
    same_language: bool,
    c: float,
    fm: Mapping[float, float | None],
    *,
    shared: int = 0,
    size_ratio: float = 0.0,
    contained_frac: float | None = None,
) -> str | None:
    """The census edge rule: "translation" | "duplicate" | None (see the module docstring)."""
    if not same_language:
        v = fm.get(XL_THETA)
        return "translation" if v is not None and v >= XL_MIN else None
    v9, v8 = fm.get(SL_THETA), fm.get(SL2_THETA)
    if v9 is not None and v9 >= SL_MIN:
        return "duplicate"
    if c >= SL2_C and v8 is not None and v8 >= SL2_MIN:
        return "duplicate"
    if c >= SL3_C and shared >= SL3_SHARED and size_ratio >= SL3_RATIO:
        return "duplicate"
    if (
        c >= SL4_C
        and shared >= SL4_SHARED
        and contained_frac is not None
        and contained_frac >= SL4_FRAC
    ):
        return "contained"
    return None


def components(nodes: Iterable[str], edges: Iterable[tuple[str, str]]) -> dict[str, str]:
    parent: dict[str, str] = {n: n for n in nodes}
    for a, b in edges:
        parent.setdefault(a, a)
        parent.setdefault(b, b)

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    return {n: find(n) for n in parent}


def family_id(members: Iterable[str]) -> str:
    return "fam-" + min(members)[:12]


def norm_stem(path: str) -> str:
    return (
        re.sub(r"\.[a-z0-9]+$", "", Path(path).name.lower())
        .replace("-wikipedia", "")
        .replace("-", "_")
    )


def series(path: str) -> str | None:
    m = re.match(rf"^([a-z0-9]+_{_LANG})_", Path(path).name.lower())
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# the census (DB + disk)
# ---------------------------------------------------------------------------


def _read_ro(dsn: str) -> tuple[list[tuple[Any, ...]], Any]:
    import psycopg

    conn = psycopg.connect(dsn)
    conn.execute("BEGIN READ ONLY")
    conn.execute("SET LOCAL statement_timeout = '30s'")
    ro = conn.execute("select current_setting('transaction_read_only')").fetchone()
    assert ro is not None and ro[0] == "on"
    rows = conn.execute(
        "SELECT doc_id::text, sha256, language, status::text FROM km.documents LIMIT 5000"
    ).fetchall()
    return rows, conn


def run(
    dsn: str, manifest: Path, canon: Path = CANON
) -> tuple[dict[str, str], dict[str, Any], list[dict[str, Any]]]:
    rows, conn = _read_ro(dsn)
    files = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    by_sha = {f["sha256"]: f for f in files}
    by_base: dict[str, list[str]] = defaultdict(list)
    for f in files:
        by_base[Path(f["path"]).name].append(f["sha256"])
    docs: dict[str, dict[str, Any]] = {}
    for doc_id, sha, lang, status in rows:
        p = canon / f"{sha}.txt"
        if not p.exists():
            continue
        m = by_sha.get(sha) or {}
        path = m.get("path") or ""
        docs[sha] = {
            "doc_id": doc_id,
            "language": lang,
            "status": status,
            "sh": shingles(lit_tokens(p.read_text(encoding="utf-8", errors="replace"))),
            "pair_id": m.get("pair_id"),
            "scan": m.get("scan_of"),
            "stem": norm_stem(path) if path else None,
            "series": series(path) if path else None,
        }
    post: dict[str, list[str]] = defaultdict(list)
    for s, d in docs.items():
        for h in d["sh"]:
            post[h].append(s)
    boiler = {h for h, v in post.items() if len(v) > DF_CAP}
    for d in docs.values():
        d["n_sh_raw"] = len(d["sh"])
        d["sh"] = d["sh"] - boiler
    shared: dict[tuple[str, str], int] = defaultdict(int)
    for h, v in post.items():
        if h in boiler:
            continue
        for a, b in combinations(sorted(v), 2):
            shared[(a, b)] += 1

    def grouped(key: str) -> set[tuple[str, str]]:
        g: dict[str, list[str]] = defaultdict(list)
        for s, d in docs.items():
            if d.get(key):
                g[str(d[key])].append(s)
        return {(a, b) for v in g.values() for a, b in combinations(sorted(v), 2)}

    k1 = grouped("pair_id")
    k3: set[tuple[str, str]] = set()
    for s, d in docs.items():
        sc = d["scan"]
        if sc and len(by_base.get(sc, [])) == 1 and by_base[sc][0] in docs and by_base[sc][0] != s:
            a, b = sorted((s, by_base[sc][0]))
            k3.add((a, b))
    k6 = {p for p in grouped("stem") if docs[p[0]]["language"] == docs[p[1]]["language"]}
    meta_rel = k1 | k3 | grouped("stem")
    sib = {
        p
        for p in grouped("series")
        if p not in meta_rel and docs[p[0]]["language"] == docs[p[1]]["language"]
    }
    cand = {
        p
        for p, n in shared.items()
        if n >= CAND_SHARED and containment(docs[p[0]]["sh"], docs[p[1]]["sh"])[0] >= CAND_C
    }
    rng = random.Random(114)
    shas = sorted(docs)
    rand: set[tuple[str, str]] = set()
    while len(rand) < 20000:
        a, b = sorted(rng.sample(shas, 2))
        if (a, b) not in meta_rel and not (
            docs[a]["series"] and docs[a]["series"] == docs[b]["series"]
        ):
            rand.add((a, b))
    need_pairs = cand | k1 | k3 | k6 | sib
    need_docs = sorted({x for p in need_pairs for x in p})
    vec: dict[str, np.ndarray] = {}
    capped: list[str] = []
    for s in need_docs:
        rs = conn.execute(
            "SELECT embedding::real[] FROM km.chunks WHERE doc_id = %s::uuid AND embedding IS NOT NULL "
            "AND NOT graphic_dropped ORDER BY seq LIMIT %s",
            (docs[s]["doc_id"], CAP + 1),
        ).fetchall()
        if len(rs) > CAP:
            capped.append(s)
            rs = rs[:CAP]
        if rs:
            m = np.asarray([r[0] for r in rs], dtype=np.float32)
            vec[s] = m / np.linalg.norm(m, axis=1, keepdims=True)
        else:
            vec[s] = np.zeros((0, 1), dtype=np.float32)
    conn.rollback()
    conn.close()
    scored: list[dict[str, Any]] = []
    content_edges: list[tuple[str, str, str]] = []
    for a, b in sorted(need_pairs):
        c, sh = containment(docs[a]["sh"], docs[b]["sh"])
        fm = {t: frac_min(vec[a], vec[b], t) for t in THETAS}
        same = docs[a]["language"] == docs[b]["language"]
        # stage 1 gates the content edge: a pair with no LIT candidate never joins by content
        na, nb = len(docs[a]["sh"]), len(docs[b]["sh"])
        ratio = min(na, nb) / max(na, nb) if max(na, nb) else 0.0
        small, big = (a, b) if na <= nb else (b, a)
        cf = frac_aligned(vec[small], vec[big], SL4_THETA)
        kind = (
            edge_kind(same, c, fm, shared=sh, size_ratio=ratio, contained_frac=cf)
            if (a, b) in cand
            else None
        )
        if kind:
            content_edges.append((a, b, kind))
        scored.append(
            {
                "a": a,
                "b": b,
                "same_language": same,
                "c": round(c, 4),
                "shared": sh,
                "size_ratio": round(ratio, 4),
                "contained_frac@0.8": None if cf is None else round(cf, 4),
                **{f"frac_min@{t}": (None if v is None else round(v, 4)) for t, v in fm.items()},
                "cand": (a, b) in cand,
                "K1": (a, b) in k1,
                "K3": (a, b) in k3,
                "K6": (a, b) in k6,
                "S": (a, b) in sib,
                "edge": kind,
            }
        )
    union_edges = [(a, b) for a, b, _k in content_edges] + sorted(k1) + sorted(k3)
    comp = components(docs.keys(), union_edges)
    members: dict[str, list[str]] = defaultdict(list)
    for s, r in comp.items():
        members[r].append(s)
    kinds: dict[str, set[str]] = defaultdict(set)
    for a, _b, k in content_edges:
        kinds[comp[a]].add(k)
    for a, b in sorted(k1):
        kinds[comp[a]].add(
            "translation" if docs[a]["language"] != docs[b]["language"] else "duplicate"
        )
    for a, _b in sorted(k3):
        kinds[comp[a]].add("scan_twin")
    fmap: dict[str, str] = {}
    per_doc: dict[str, Any] = {}
    for r, ms in members.items():
        if len(ms) < 2:
            continue
        fid = family_id(ms)
        for s in ms:
            fmap[s] = fid
            per_doc[s] = {
                "family": fid,
                "language": docs[s]["language"],
                "kinds": sorted(kinds[r]),
                "size": len(ms),
            }
    sc_by = {(x["a"], x["b"]): x for x in scored}

    def recall(ps: set[tuple[str, str]]) -> dict[str, int]:
        return {
            "n": len(ps),
            "same_family": sum(1 for a, b in ps if comp[a] == comp[b]),
            "content_edge": sum(1 for p in ps if sc_by.get(p, {}).get("edge")),
        }

    def band(ps: Iterable[tuple[str, str]], key: str) -> list[float]:
        v = sorted(x for x in (sc_by[p][key] for p in ps if p in sc_by) if x is not None)
        return [v[0], v[len(v) // 2], v[-1]] if v else []

    fam_sizes: dict[str, int] = defaultdict(int)
    for f in fmap.values():
        fam_sizes[f] += 1
    meta = {
        "method": {
            "k": K,
            "df_cap": DF_CAP,
            "candidate": f"c >= {CAND_C} and shared >= {CAND_SHARED}",
            "translation": f"cross-language frac_min@{XL_THETA} >= {XL_MIN}",
            "duplicate": (
                f"same-language frac_min@{SL_THETA} >= {SL_MIN} OR (c >= {SL2_C} AND frac_min@{SL2_THETA} >= {SL2_MIN})"
                f" OR (c >= {SL3_C} AND shared >= {SL3_SHARED} AND size_ratio >= {SL3_RATIO})"
            ),
            "contained": (
                f"same-language c >= {SL4_C} AND shared >= {SL4_SHARED} AND the smaller document's frac@{SL4_THETA} "
                f"into the bigger >= {SL4_FRAC} (v1.1)"
            ),
            "union": "content edges ∪ manifest pair_id ∪ manifest scan_of (unique basename)",
            "sample": SAMPLE,
            "cap": CAP,
            "documents_over_cap": len(capped),
            "oi201": "km.documents one LIMIT-bounded SELECT; km.chunks by doc_id (index) LIMIT CAP+1; BEGIN READ ONLY",
        },
        "documents_with_canon": len(docs),
        "documents_in_families": len(fmap),
        "families": len(fam_sizes),
        "family_size_hist": {str(n): c for n, c in sorted(Counter(fam_sizes.values()).items())},
        "content_edges": {
            k: sum(1 for *_x, kk in content_edges if kk == k)
            for k in ("translation", "duplicate", "contained")
        },
        "unjoinable_by_content": sorted(s for s, d in docs.items() if d["n_sh_raw"] < MIN_SHINGLES),
        "validation": {
            "K1_pair_id": recall(k1),
            "K3_scan_twin": recall(k3),
            "K6_same_stem_same_language": recall(k6),
            "S_series_siblings_known_worse": recall(sib),
            "R_random_20000_same_family": sum(1 for a, b in rand if comp[a] == comp[b]),
            "R_random_expected_from_family_sizes": round(
                20000
                * sum(n * (n - 1) / 2 for n in fam_sizes.values())
                / (len(docs) * (len(docs) - 1) / 2),
                2,
            ),
            "bands_[min,median,max]": {
                "K6_frac_min@0.8_same_stem": band(k6, f"frac_min@{SL2_THETA}"),
                "S_frac_min@0.8_siblings_c_ge_SL2_C": band(
                    {p for p in sib if sc_by.get(p, {}).get("c", 0) >= SL2_C},
                    f"frac_min@{SL2_THETA}",
                ),
                "S_frac_min@0.9_siblings": band(sib, f"frac_min@{SL_THETA}"),
                "cross_language_edges_frac_min@0.75": band(
                    {(a, b) for a, b, k in content_edges if k == "translation"},
                    f"frac_min@{XL_THETA}",
                ),
            },
        },
        "documents": dict(sorted(per_doc.items())),
    }
    return dict(sorted(fmap.items())), meta, scored


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--meta", type=Path, required=True)
    ap.add_argument("--local", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    a = ap.parse_args(argv)
    fmap, meta, scored = run(os.environ["KM_DATABASE_URL"], a.manifest)
    a.out.write_text(json.dumps(fmap, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    meta["map_sha256"] = hashlib.sha256(a.out.read_bytes()).hexdigest()
    a.meta.write_text(
        json.dumps(meta, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    a.local.parent.mkdir(parents=True, exist_ok=True)
    with open(a.local, "w", encoding="utf-8") as f:
        for x in scored:
            f.write(json.dumps(x) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
