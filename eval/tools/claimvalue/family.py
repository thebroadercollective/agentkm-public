"""The document FAMILY function of lane CV (Fable plan r1 MAJOR 1): two documents are one family when ANY of these says so —

* the merged translation family map (eval/packs/retrieval-silver/family-map-v1.1.json: sha256 -> family id);
* the run manifest's ``scan_of`` (a scan rendering of a born-digital file, joined by UNIQUE basename — an ambiguous
  basename joins nothing, family_census.py's rule);
* the run manifest's ``differential_pair`` (the twin's sha256) and ``pair_id`` (a shared pair label).

Families are the connected components of the union (union-find). A document no source mentions is its own family. The
family-map alone left every scan twin split (0 of 77 scan_of pairs shared a family id — Fable r1).
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
FAMILY_MAP = REPO / "eval/packs/retrieval-silver/family-map-v1.1.json"
MANIFEST = REPO / "eval/real/corpus/manifest.json"


class FamilyFn:
    """sha256 -> a family key (the component's smallest sha, prefixed ``fam:``); ``edges`` counts joins by source."""

    def __init__(self, parent: dict[str, str], edges: Counter[str]) -> None:
        self._parent = parent
        self.edges = edges

    def _find(self, x: str) -> str:
        p = self._parent
        root = x
        while p.get(root, root) != root:
            root = p[root]
        while p.get(x, x) != root:
            p[x], x = root, p[x]
        return root

    def __call__(self, sha: str) -> str:
        return "fam:" + self._find(sha)


def build_family_fn(family_map: Mapping[str, str], files: Iterable[Mapping[str, Any]]) -> FamilyFn:
    parent: dict[str, str] = {}
    edges: Counter[str] = Counter()

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: str, b: str, source: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            lo, hi = sorted((ra, rb))
            parent[hi] = lo
            edges[source] += 1

    by_fam: dict[str, list[str]] = defaultdict(list)
    for sha, fam in family_map.items():
        by_fam[fam].append(sha)
    for members in by_fam.values():
        for other in members[1:]:
            union(members[0], other, "family_map")
    files = list(files)
    by_base: dict[str, list[str]] = defaultdict(list)
    for f in files:
        by_base[Path(str(f["path"])).name].append(str(f["sha256"]))
    by_pair: dict[str, list[str]] = defaultdict(list)
    for f in files:
        sha = str(f["sha256"])
        scan = f.get("scan_of")
        if scan:
            hits = [h for h in by_base.get(str(scan), []) if h != sha]
            if len(hits) == 1:
                union(sha, hits[0], "scan_of")
        twin = f.get("differential_pair")
        if twin:
            union(sha, str(twin), "differential_pair")
        pid = f.get("pair_id")
        if pid:
            by_pair[str(pid)].append(sha)
    for members in by_pair.values():
        for other in members[1:]:
            union(members[0], other, "pair_id")
    return FamilyFn(parent, edges)


def load_family_fn(family_map: Path = FAMILY_MAP, manifest: Path = MANIFEST) -> FamilyFn:
    return build_family_fn(
        json.loads(family_map.read_text()), json.loads(manifest.read_text())["files"]
    )
