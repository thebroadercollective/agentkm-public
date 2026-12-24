"""One document's checkable claims -> indicator rows (PREREG P1). Rows carry NO text: arm, page, figure cluster, value type, the
B1 and q06 classes, the primary MISS (page truth, q07 tokens), the split-token MISS, the B2 clip-truth MISS (FIG only) and the
seeded-misread detection (FIG hits only)."""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Any

from figcheck import tokens as T


@dataclass(frozen=True)
class Claim:
    cs: int
    ce: int
    vtype: str
    vraw: str
    script: str


@dataclass(frozen=True)
class FigInfo:
    b1: str
    q06: str
    harvest_kind: str
    desc_kind: str
    clip_text: str


def page_truth(
    canon: str, segs: list[tuple[int, int, int]], regions: list[tuple[int, int, str]]
) -> dict[int, str]:
    """Each page's canon text with every figure-text fence body blanked (q07)."""
    mask = bytearray(len(canon))
    for s, e, _p in regions:
        mask[s:e] = b"\x01" * (e - s)
    pages: dict[int, list[str]] = {}
    for s, e, p in segs:
        seg = canon[s:e]
        m = mask[s:e]
        if any(m):
            seg = "".join(" " if m[i] else ch for i, ch in enumerate(seg))
        pages.setdefault(p, []).append(seg)
    return {p: " ".join(v) for p, v in pages.items()}


def score_document(
    doc: int,
    canon: str,
    segs: list[tuple[int, int, int]],
    regions: list[tuple[int, int, str]],
    claims: list[Claim],
    figs: dict[str, FigInfo],
    b3: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """`b3` (PREREG-v3; figure path -> B3 class) adds the v3 columns "b3", "miss_join" and "pert3"; without it the rows are
    exactly the v1/v2 rows."""
    segs = sorted(segs)
    starts = [s[0] for s in segs]
    rstarts = [r[0] for r in regions]
    text = page_truth(canon, segs, regions)
    truth = {p: T.nums(t) for p, t in text.items()}
    truth_split = {p: T.nums_split(t) for p, t in text.items()}
    truth_join = {p: T.nums_join(t) for p, t in text.items()} if b3 is not None else {}
    clip_truth = {path: T.nums(fi.clip_text) for path, fi in figs.items()}
    rows: list[dict[str, Any]] = []
    for c in claims:
        vn = T.nums(c.vraw, 2)
        if not vn:
            continue
        k = bisect.bisect_right(starts, c.cs) - 1
        if k < 0 or not (segs[k][0] <= c.cs < segs[k][1]):
            continue
        page = segs[k][2]
        j = bisect.bisect_right(rstarts, c.cs) - 1
        in_fig = j >= 0 and regions[j][0] <= c.cs and c.ce <= regions[j][1]
        pn = truth.get(page, set())
        miss = int(not vn <= pn)
        row: dict[str, Any] = {
            "doc": doc,
            "page": page,
            "arm": "FIG" if in_fig else "TXT",
            "vtype": c.vtype,
            "script": c.script,
            "miss": miss,
            "miss_split": int(not vn <= truth_split.get(page, set())),
            "miss_clip": None,
            "pert": None,
            "pert2": None,
            "cluster": f"{doc}:p{page}",
            "b1": "-",
            "q06": "-",
            "harvest_kind": "-",
            "desc_kind": "-",
        }
        if in_fig:
            path = regions[j][2]
            fi = figs.get(path)
            row["cluster"] = f"{doc}:{path}"
            row["b1"] = fi.b1 if fi else "NOCLIP"
            row["q06"] = fi.q06 if fi else "UNKNOWN"
            row["harvest_kind"] = fi.harvest_kind if fi else "?"
            row["desc_kind"] = fi.desc_kind if fi else "?"
            row["miss_clip"] = int(not vn <= clip_truth[path]) if fi else None
            if not miss:
                row["pert"] = int(T.perturb(vn, c.cs) not in pn)
            # PREREG-v2 V4: EVERY FIG claim is perturbed (hits and misses), detection read on the split-token truth
            row["pert2"] = int(T.perturb(vn, c.cs) not in truth_split.get(page, set()))
        if b3 is not None:
            # PREREG-v3 V3-T / V3-s: the join truth on both arms; EVERY FIG claim perturbed against it
            tj = truth_join.get(page, set())
            row["b3"] = (b3.get(regions[j][2], "NOCLIP")) if in_fig else "-"
            row["miss_join"] = int(not vn <= tj)
            row["pert3"] = int(T.perturb(vn, c.cs) not in tj) if in_fig else None
        rows.append(row)
    return rows
