"""Session 114 lane L-TX — the FAMILY populations for the retrieval readings (owner ruling R-114-4, lane rule 25).

The corpus holds parallel translations and same-language duplicates of some documents; a relevant passage then exists
as several copies, and an arm that retrieves ANOTHER copy of a passage the baseline already holds reads as a "gain"
under the per-judgment population (``rp_readings`` all_judged). This module supplies GROUPINGS of one question's
relevant units (lane L-RD's ``GroupFn`` seam in ``oi341x_fliprules``: units -> groups, a group is hit when ANY member is):

``passage_groups`` (the REQUIRED ``family_collapsed`` population, plan review r1 D-1 revised) — PASSAGE-PRESERVING:
    1. units of ONE document whose spans overlap are one passage ("atoms"); there is NO same-document edge;
    2. atoms in DIFFERENT documents of one family (the committed family map: translations + same-language duplicates +
       contained pages) are linked when their covering chunks ALIGN — max cosine of the frozen chunk vectors >=
       ``align_cos`` (ALIGN_COS 0.80, the D-7 validated level; ALIGN_COS_SENSITIVITY 0.75 is the sensitivity line);
    3. groups are built over those CROSS-DOCUMENT links only. Two atoms of one document share a group only when a COMMON
       foreign atom aligns >= the level to BOTH ("bridged", e.g. one passage split over two chunks whose one copy in
       another document aligns to both) — never through a same-document edge and never by chain bridging through
       different foreign atoms (branch review r2 MAJOR 1 retired the refusal guard that orphaned chunk-split passages;
       review r3 MINOR 1 tightened chain bridging). ``bridge_report`` lists every bridged pair with its common foreign
       neighbour; an unbridged same-document pair in one group is impossible and is counted (must be 0).
    A unit with no frozen vector never merges across documents.
``document_family_groups`` (REPORT-ONLY coarse bound) — one group per (question, family-or-document): it merges every
    passage of one document and of its family, so it can hide a genuinely new passage (named by its predicate).
Vectors are frozen ONCE (``freeze_unit_vectors``: one bounded READ ONLY read, by doc_id then by chunk_id) into a
local-only ``.npz`` whose sha256 the reading records; every reader after the freeze is offline. The vectors are
embeddings (NFR-1): the file is never committed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "ALIGN_COS",
    "ALIGN_COS_SENSITIVITY",
    "FIRST_CLASS",
    "UnitKey",
    "document_family_groups",
    "freeze_unit_vectors",
    "group_hits",
    "load_unit_vectors",
    "passage_group_fn",
    "passage_groups",
    "bridge_report",
    "priority_class",
    "save_unit_vectors",
    "unit_key",
]

#: the passage alignment level of the REQUIRED family_passage population — controller disposition D-7 (session 114; the
#: blind validation kit eval/reports/session-114/lanes/tx/d7/: 0.75 over-joined its margin stratum 0.75-0.80 (4 of 6 "no"),
#: lenient agreement peaks at 0.80). An INSTRUMENT pin, not a km.toml lever; 0.75 is printed beside it as a sensitivity line.
ALIGN_COS = 0.80
ALIGN_COS_SENSITIVITY = 0.75
FIRST_CLASS = frozenset(
    {"ru", "zh", "es"}
)  # R-114-6: the owner's first-class non-English document languages

UnitKey = tuple[str, int, int]
Unit = Mapping[str, Any]
Groups = list[list[Unit]]
GroupFn = Callable[[list[Unit]], Groups]


def unit_key(u: Unit) -> UnitKey:
    return (str(u.get("doc")), int(u["char_start"]), int(u["char_end"]))


def priority_class(pair: str) -> str:
    """R-114-5/6 class of a CELL (<question language>-<document language>): P1 en -> first-class non-en; P2 en -> any
    other non-en, and non-en -> non-en; P3 non-en -> en; "en-en" the own-language cell. Offered as a helper — lane L-RD
    owns the reader's priority classes."""
    ql, _, dl = pair.partition("-")
    if ql == "en" and dl == "en":
        return "en-en"
    if ql == "en":
        return "P1" if dl in FIRST_CLASS else "P2"
    return "P3" if dl == "en" else "P2"


def _overlap(a: Unit, b: Unit) -> bool:
    return max(int(a["char_start"]), int(b["char_start"])) < min(
        int(a["char_end"]), int(b["char_end"])
    )


class _DSU:
    def __init__(self, n: int) -> None:
        self.p = list(range(n))

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def _ordered(units: Sequence[Unit]) -> list[Unit]:
    """Deterministic order independent of the caller's (the seam must not depend on judgment order)."""
    return sorted(units, key=lambda u: (unit_key(u), int(u.get("grade", 0))))


def _atoms_and_edges(
    units: Sequence[Unit],
    family_of_doc: Mapping[str, str | None],
    vectors: Mapping[UnitKey, np.ndarray],
    align_cos: float,
) -> tuple[list[Unit], list[int], list[int], list[tuple[float, int, int]]]:
    """(ordered units, atom id per unit, atom ids, cross-document same-family edges >= align_cos as (cosine, a, b))."""
    us = _ordered(units)
    n = len(us)
    atoms = _DSU(n)
    for i in range(n):
        for j in range(i + 1, n):
            if us[i].get("doc") == us[j].get("doc") and _overlap(us[i], us[j]):
                atoms.union(i, j)
    atom_of = [atoms.find(i) for i in range(n)]
    atom_ids = sorted(set(atom_of))
    doc_of_atom = {a: str(us[a].get("doc")) for a in atom_ids}
    members = {a: [i for i in range(n) if atom_of[i] == a] for a in atom_ids}

    def atom_vec(a: int) -> np.ndarray | None:
        vs = [vectors[unit_key(us[i])] for i in members[a] if unit_key(us[i]) in vectors]
        vs = [v for v in vs if v.size]
        return np.vstack(vs) if vs else None

    av = {a: atom_vec(a) for a in atom_ids}
    edges: list[tuple[float, int, int]] = []
    for x, a in enumerate(atom_ids):
        for b in atom_ids[x + 1 :]:
            da, db = doc_of_atom[a], doc_of_atom[b]
            fa, fb = family_of_doc.get(da), family_of_doc.get(db)
            if da == db or fa is None or fa != fb:
                continue  # never a same-document edge: two atoms of one document meet only through foreign copies
            va, vb = av[a], av[b]
            if va is None or vb is None:
                continue
            m = float((va @ vb.T).max())
            if m >= align_cos:
                edges.append((m, a, b))
    edges.sort(key=lambda t: (-t[0], t[1], t[2]))
    return us, atom_of, atom_ids, edges


def _group_atoms(
    us: list[Unit],
    atom_ids: list[int],
    edges: list[tuple[float, int, int]],
    *,
    bridge: bool = True,
) -> tuple[_DSU, dict[tuple[int, int], int], int]:
    """Greedy union of atoms over cross-document edges in descending cosine (ties by atom id). A merge is ACCEPTED only
    if, afterwards, every pair of atoms of ONE document in the merged group has a COMMON foreign neighbour — one atom of
    another document with an edge >= the level to BOTH (controller rule after branch review r3 MINOR 1: no chain bridging
    through different foreign atoms). ``bridge=False``: a merge that would put two atoms of one document into one group is
    always refused (the NO-BRIDGE map of the two-map rule). Returns (the union-find, the common foreign neighbour chosen per same-document pair
    = the one maximising min(cos), and the number of refused merges)."""
    nb: dict[int, dict[int, float]] = {a: {} for a in atom_ids}
    for m, a, b in edges:
        nb[a][b] = m
        nb[b][a] = m
    grp = _DSU(len(us))
    members: dict[int, list[int]] = {a: [a] for a in atom_ids}
    common: dict[tuple[int, int], int] = {}
    refused = 0

    def doc(a: int) -> str:
        return str(us[a].get("doc"))

    def common_neighbour(x: int, y: int) -> int | None:
        both = [f for f in nb[x] if f in nb[y] and doc(f) != doc(x)]
        return max(both, key=lambda f: (min(nb[x][f], nb[y][f]), -f)) if both else None

    for _m, a, b in edges:
        ra, rb = grp.find(a), grp.find(b)
        if ra == rb:
            continue
        pending: dict[tuple[int, int], int] = {}
        ok = True
        for x in members[ra]:
            for y in members[rb]:
                if doc(x) == doc(y):
                    # bridge=False (the NO-BRIDGE map, D-7 round-2 disposition): same-document atoms never share a group
                    f = common_neighbour(x, y) if bridge else None
                    if f is None:
                        ok = False
                        break
                    pending[(min(x, y), max(x, y))] = f
            if not ok:
                break
        if not ok:
            refused += 1
            continue
        grp.union(ra, rb)
        r = grp.find(ra)
        members[r] = members[ra] + members[rb] if r == ra else members[rb] + members[ra]
        common.update(pending)
    return grp, common, refused


def passage_groups(
    units: Sequence[Unit],
    family_of_doc: Mapping[str, str | None],
    vectors: Mapping[UnitKey, np.ndarray],
    *,
    align_cos: float = ALIGN_COS,
    bridge: bool = True,
) -> Groups:
    """Groups of atoms linked by CROSS-DOCUMENT same-family edges >= ``align_cos`` (never a same-document edge). Two atoms
    of one document share a group ONLY if a COMMON foreign atom aligns >= ``align_cos`` to BOTH ("bridged", e.g. a passage
    split over two chunks of doc A whose one copy in doc B aligns to both) — no chain bridging through different foreign
    atoms (``_group_atoms``)."""
    us, atom_of, atom_ids, edges = _atoms_and_edges(units, family_of_doc, vectors, align_cos)
    grp, _common, _refused = _group_atoms(us, atom_ids, edges, bridge=bridge)
    out: dict[int, list[Unit]] = {}
    for i in range(len(us)):
        out.setdefault(grp.find(atom_of[i]), []).append(us[i])
    return [out[k] for k in sorted(out)]


def bridge_report(
    units: Sequence[Unit],
    family_of_doc: Mapping[str, str | None],
    vectors: Mapping[UnitKey, np.ndarray],
    *,
    align_cos: float = ALIGN_COS,
) -> dict[str, Any]:
    """The same-document atom pairs that share a group. BRIDGED = the pair has a common foreign neighbour (listed:
    both spans and the common foreign atom with its cosine to each); UNBRIDGED = any other same-document pair in one group
    — MUST be 0. ``refused_chain_merges`` counts the merges the common-neighbour rule refused;
    ``rule_satisfying_pairs_kept_apart`` lists same-document pairs that HAVE a common foreign neighbour yet sit in two
    groups (the rule is a NECESSARY condition; the greedy keeps them apart when the joining edge would also merge
    same-document pairs with no common neighbour)."""
    us, atom_of, atom_ids, edges = _atoms_and_edges(units, family_of_doc, vectors, align_cos)
    grp, common, refused = _group_atoms(us, atom_ids, edges)
    cos: dict[tuple[int, int], float] = {}
    for m, a, b in edges:
        cos[(a, b)] = cos[(b, a)] = m

    def span(a: int) -> list[Any]:
        ms = [us[i] for i in range(len(us)) if atom_of[i] == a]
        return [
            str(us[a]["doc"]),
            min(int(u["char_start"]) for u in ms),
            max(int(u["char_end"]) for u in ms),
        ]

    nb: dict[int, dict[int, float]] = {a: {} for a in atom_ids}
    for m, a, b in edges:
        nb[a][b] = m
        nb[b][a] = m
    bridged, unbridged, kept_apart = [], [], []
    for x, a in enumerate(atom_ids):
        for b in atom_ids[x + 1 :]:
            if us[a].get("doc") != us[b].get("doc"):
                continue
            if grp.find(a) != grp.find(b):
                # review r4 MINOR 1: a pair that SATISFIES the rule (a common foreign atom >= the level to both) can still
                # be kept apart when joining the two groups would also join same-document pairs with NO common neighbour
                both = [f for f in nb[a] if f in nb[b]]
                if both:
                    f = max(both, key=lambda f: (min(nb[a][f], nb[b][f]), -f))
                    kept_apart.append(
                        {
                            "a": span(a),
                            "b": span(b),
                            "common_foreign_neighbour": span(f),
                            "cos_a": round(nb[a][f], 4),
                            "cos_b": round(nb[b][f], 4),
                        }
                    )
                continue
            f = common.get((min(a, b), max(a, b)))
            if f is None:
                unbridged.append({"a": span(a), "b": span(b)})
                continue
            bridged.append(
                {
                    "a": span(a),
                    "b": span(b),
                    "common_foreign_neighbour": span(f),
                    "cos_a": round(cos[(a, f)], 4),
                    "cos_b": round(cos[(b, f)], 4),
                }
            )
    return {
        "align_cos": align_cos,
        "bridged_same_doc_merges": bridged,
        "unbridged_same_doc_merges": unbridged,
        "refused_chain_merges": refused,
        "rule_satisfying_pairs_kept_apart": kept_apart,
    }


def passage_group_fn(
    family_of_doc: Mapping[str, str | None],
    vectors: Mapping[UnitKey, np.ndarray],
    *,
    align_cos: float = ALIGN_COS,
    bridge: bool = True,
) -> GroupFn:
    fam, vec = dict(family_of_doc), dict(vectors)
    return lambda units: passage_groups(units, fam, vec, align_cos=align_cos, bridge=bridge)


def document_family_groups(
    units: Sequence[Unit], family_of_doc: Mapping[str, str | None]
) -> Groups:
    """REPORT-ONLY coarse bound: one group per (family-or-document) — every passage of one document and its family."""
    out: dict[str, list[Unit]] = {}
    for u in _ordered(units):
        d = str(u.get("doc"))
        f = family_of_doc.get(d)
        out.setdefault(f"family:{f}" if f is not None else f"doc:{d}", []).append(u)
    return [out[k] for k in sorted(out)]


def group_hits(groups: Groups, hit_keys: set[UnitKey]) -> int:
    """Groups with at least one member unit in ``hit_keys`` (test helper; readers use their own hit rule)."""
    return sum(1 for g in groups if any(unit_key(u) in hit_keys for u in g))


# ---------------------------------------------------------------------------
# the frozen covering-chunk vectors (local-only; embeddings never committed)
# ---------------------------------------------------------------------------


def save_unit_vectors(store: Mapping[UnitKey, np.ndarray], path: Path) -> str:
    keys = sorted(store)
    arrays = {f"v{i}": np.asarray(store[k], dtype=np.float32) for i, k in enumerate(keys)}
    index = json.dumps([list(k) for k in keys], ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        np.savez(f, __index__=np.frombuffer(index.encode("utf-8"), dtype=np.uint8), **arrays)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_unit_vectors(path: Path) -> dict[UnitKey, np.ndarray]:
    with np.load(path) as z:
        index = json.loads(bytes(z["__index__"]).decode("utf-8"))
        return {
            (str(d), int(s), int(e)): np.asarray(z[f"v{i}"]) for i, (d, s, e) in enumerate(index)
        }


def freeze_unit_vectors(
    units: Sequence[Unit], path_to_doc_id: Mapping[str, str], dsn: str, out: Path
) -> dict[str, Any]:
    """ONE bounded READ ONLY freeze: the chunks overlapping each unit's span (km.chunks by doc_id, index-backed, spans
    only), then their vectors by chunk_id (pkey) — normalised, saved to ``out`` (local-only). Returns counts + sha256."""
    import psycopg

    docs = sorted({str(u["doc"]) for u in units if str(u["doc"]) in path_to_doc_id})
    doc_ids = sorted({path_to_doc_id[d] for d in docs})
    with psycopg.connect(dsn) as conn:
        conn.execute("BEGIN READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '30s'")
        ro = conn.execute("select current_setting('transaction_read_only')").fetchone()
        assert ro is not None and ro[0] == "on"
        spans = conn.execute(
            "SELECT chunk_id::text, doc_id::text, char_start, char_end FROM km.chunks "
            "WHERE doc_id = ANY(%s::uuid[]) AND embedding IS NOT NULL AND NOT graphic_dropped LIMIT 200000",
            (doc_ids,),
        ).fetchall()
        by_doc: dict[str, list[tuple[str, int, int]]] = {}
        for cid, did, s, e in spans:
            by_doc.setdefault(did, []).append((cid, int(s), int(e)))
        cover: dict[UnitKey, list[str]] = {}
        for u in units:
            d = str(u["doc"])
            if d not in path_to_doc_id:
                continue
            k = unit_key(u)
            cover[k] = sorted(
                cid
                for cid, s, e in by_doc.get(path_to_doc_id[d], [])
                if max(s, k[1]) < min(e, k[2])
            )
        need = sorted({c for cs in cover.values() for c in cs})
        rows = conn.execute(
            "SELECT chunk_id::text, embedding::real[] FROM km.chunks WHERE chunk_id = ANY(%s::uuid[]) LIMIT 20000",
            (need,),
        ).fetchall()
        conn.rollback()
    vec = {}
    for cid, e in rows:
        v = np.asarray(e, dtype=np.float32)
        vec[cid] = v / np.linalg.norm(v)
    store = {
        k: np.vstack([vec[c] for c in cs if c in vec])
        for k, cs in cover.items()
        if any(c in vec for c in cs)
    }
    sha = save_unit_vectors(store, out)
    return {
        "units": len({unit_key(u) for u in units}),
        "units_resolved_to_a_document": len(cover),
        "units_with_vectors": len(store),
        "covering_chunks": len(need),
        "vectors_read": len(vec),
        "sha256": sha,
    }


# ---------------------------------------------------------------------------
# the PER-UNIT passage-alignment map (controller-pinned interface for lane L-RD's reader, --alignment-map)
# ---------------------------------------------------------------------------
#: one JSONL row per passage ATOM of a judged pack: {"doc_sha256", "char_start", "char_end", "group"}. Atoms are the
#: overlap-connected spans of one document over ALL the pack's relevant units (so atoms of one document are disjoint and a
#: relevant unit overlaps exactly one row of its document). Rows are ONE PER ATOM. Two rows of DIFFERENT documents share a
#: group when they are aligned copies in one family; two rows of ONE document share a group only via a COMMON foreign atom
#: aligned >= the level to both (passage_groups' rule; branch review r3 MAJOR 2). That condition is NECESSARY, not
#: sufficient: a pair that meets it stays in two groups when joining them would also join a same-document pair with NO
#: common neighbour (bridge_report lists such pairs as rule_satisfying_pairs_kept_apart; review r4 MINOR 1).


def alignment_rows(
    units: Sequence[Unit],
    sha_of_doc: Mapping[str, str],
    family_of_doc: Mapping[str, str | None],
    vectors: Mapping[UnitKey, np.ndarray],
    *,
    align_cos: float = ALIGN_COS,
    bridge: bool = True,
) -> list[dict[str, Any]]:
    uniq = {unit_key(u): u for u in units if str(u.get("doc")) in sha_of_doc}
    groups = passage_groups(
        list(uniq.values()), family_of_doc, vectors, align_cos=align_cos, bridge=bridge
    )
    rows: list[dict[str, Any]] = []
    for g in groups:
        # one row per ATOM (overlap-connected units of one document) — a bridged group holds two atoms of one document
        atoms: list[tuple[str, int, int]] = []
        by_doc: dict[str, list[Unit]] = {}
        for u in g:
            by_doc.setdefault(str(u["doc"]), []).append(u)
        for d, us in sorted(by_doc.items()):
            spans = sorted((int(u["char_start"]), int(u["char_end"])) for u in us)
            lo, hi = spans[0]
            for a, b in spans[1:]:
                if a < hi:
                    hi = max(hi, b)
                else:
                    atoms.append((sha_of_doc[d], lo, hi))
                    lo, hi = a, b
            atoms.append((sha_of_doc[d], lo, hi))
        gid = "grp-" + hashlib.sha256(json.dumps(sorted(atoms)).encode()).hexdigest()[:16]
        rows += [
            {"doc_sha256": s_, "char_start": a, "char_end": b, "group": gid}
            for s_, a, b in sorted(atoms)
        ]
    return sorted(rows, key=lambda r: (r["doc_sha256"], r["char_start"], r["char_end"]))


def alignment_group_fn(rows: Sequence[Mapping[str, Any]], sha_of_doc: Mapping[str, str]) -> GroupFn:
    """The READER side of the map (mirrors lane L-RD's --alignment-map semantics): a unit maps to the row of its document
    whose span overlaps it; ambiguity REFUSES (ValueError); an unmapped unit is its own group."""
    by_sha: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        by_sha.setdefault(str(r["doc_sha256"]), []).append(r)

    def fn(units: list[Unit]) -> Groups:
        out: dict[str, list[Unit]] = {}
        for u in _ordered(units):
            sha = sha_of_doc.get(str(u.get("doc")))
            hits = [r for r in by_sha.get(sha or "", []) if _overlap(r, u)]
            groups = {str(r["group"]) for r in hits}
            if len(groups) > 1:
                raise ValueError(f"unit {unit_key(u)} overlaps rows of {len(groups)} groups")
            key = next(iter(groups)) if groups else "unit:" + json.dumps(list(unit_key(u)))
            out.setdefault(key, []).append(u)
        return [out[k] for k in sorted(out)]

    return fn


def _main(argv: list[str] | None = None) -> int:
    """CLI: ``freeze`` the covering-chunk vectors of a pack's relevant units (READ ONLY km), then ``align-map``."""
    import argparse
    import os

    ap = argparse.ArgumentParser(prog="rp_family")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("freeze", "align-map"):
        p = sub.add_parser(name)
        p.add_argument(
            "--pack",
            type=Path,
            required=True,
            help="folded pack queries.jsonl (grade >= 2 judgments)",
        )
        p.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
        p.add_argument("--vectors", type=Path, required=True, help="the frozen .npz (local-only)")
        if name == "align-map":
            p.add_argument(
                "--family-map", type=Path, required=True, help="flat {doc sha256: family id}"
            )
            p.add_argument("--out", type=Path, required=True)
            p.add_argument("--align-cos", type=float, default=ALIGN_COS)
            p.add_argument(
                "--no-bridge",
                action="store_true",
                help="same-document atoms never share a group (the NO-BRIDGE map of the two-map rule)",
            )
    a = ap.parse_args(argv)
    units = [
        j
        for line in a.pack.read_text(encoding="utf-8").splitlines()
        if line.strip()
        for j in json.loads(line).get("judgments", [])
        if int(j.get("grade", 0)) >= 2
    ]
    files = json.loads(a.manifest.read_text(encoding="utf-8"))["files"]
    sha_of_doc = {f["path"]: f["sha256"] for f in files}
    if a.cmd == "freeze":
        import psycopg

        shas = sorted({sha_of_doc[str(u["doc"])] for u in units if str(u["doc"]) in sha_of_doc})
        with psycopg.connect(os.environ["KM_DATABASE_URL"]) as conn:
            conn.execute("BEGIN READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '30s'")
            got = conn.execute(
                "SELECT sha256, doc_id::text FROM km.documents WHERE sha256 = ANY(%s) LIMIT 5000",
                (shas,),
            ).fetchall()
            conn.rollback()
        doc_id_of_sha = dict(got)
        path_to_doc_id = {p: doc_id_of_sha[s] for p, s in sha_of_doc.items() if s in doc_id_of_sha}
        rep = freeze_unit_vectors(units, path_to_doc_id, os.environ["KM_DATABASE_URL"], a.vectors)
        print(json.dumps(rep, sort_keys=True))
        return 0
    fmap = json.loads(a.family_map.read_text(encoding="utf-8"))
    family_of_doc = {p: fmap.get(s) for p, s in sha_of_doc.items()}
    rows = alignment_rows(
        units,
        sha_of_doc,
        family_of_doc,
        load_unit_vectors(a.vectors),
        align_cos=a.align_cos,
        bridge=not a.no_bridge,
    )
    a.out.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    groups: dict[str, int] = {}
    for r in rows:
        groups[r["group"]] = groups.get(r["group"], 0) + 1
    print(
        json.dumps(
            {
                "rows": len(rows),
                "groups": len(groups),
                "multi_row_groups": sum(1 for n in groups.values() if n > 1),
                "vectors_sha256": hashlib.sha256(a.vectors.read_bytes()).hexdigest(),
                "family_map_sha256": hashlib.sha256(a.family_map.read_bytes()).hexdigest(),
                "out_sha256": hashlib.sha256(a.out.read_bytes()).hexdigest(),
                "bridge": not a.no_bridge,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
