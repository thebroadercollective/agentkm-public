"""P0a — the Wave 10 e-Smoke sample: a seeded, proportional, stratified draw of the final list (plan r4 7.0.1).

Governing text: ``docs/plans/session-143/wave-10-pre-reset-plan.md`` r4 (commit c9972f3cc) section 7.0.1; owner rulings
R-143-24 / R-143-25 / R-143-26; controller decisions D-545 (a), D-548, D-549, D-554; review fixes
``eval/reports/session-143/plan-review/REVIEW-PLAN-r3-fable.txt`` MAJOR-2 and ``REVIEW-PLAN-r4-scoped-fable.txt``
MINOR-2 / MINOR-3 / MINOR-4 / NIT-1. Lane L2 s143-esmoke, session 143.

This is a NEW tool, not a mode of ``eval/tools/e_smoke_subset.py``: that tool is Wave 9's rule (lowest sha, fixed
quotas) and stays byte-for-byte as it was; only the output shape (stamp, counts-only summary, local-only rows) is
borrowed from it.

THE RULE (r4 7.0.1, as executed here)
  cell     = (source_type, group, language-or-None), where the third key is the row's ``language`` ONLY inside the
             ``other`` group (None for the five named groups; a null ``language`` inside ``other`` is its own cell).
  k_c      = max(1, floor(0.10 * n_c + 0.5)), computed in integers as max(1, (n_c + 5) // 10).
  rank     = lower-case hex SHA-256 over the UTF-8 bytes of SEED + ":" + the row's sha256 (64 lower-case hex); rows sort
             ascending by that string. SEED = "agentkm-w10-esmoke-r3" (kept by r4).
  step P   = the first k_c rows of every cell by rank (the proportional draw).
  clauses  = additive, in the fixed order C1, C1b, C2, C3, C4 (routes in ROUTE_ORDER), C5 (groups in GROUP_ORDER),
             marker. Each clause tests the DRAW SO FAR (step P plus every earlier clause's additions; review r4
             MINOR-4) and, only if that holds no candidate, adds its lowest-rank candidate.
    C1   whole documents: a row of the frozen STAY-WHOLE set (L5, D-554).
    C1b  a row with manifest ``pe`` > 60.
    C2   the dense-document path: a row of L1's frozen dense candidates with ``primary`` true (L1's stated predicate:
         latest extraction run isolated_n > 0 OR flagged_n > 0 OR truncation_failures > 0).
    C3   attachments: an e-mail row that intake's ``parse_eml`` gives at least one attachment (frozen by ``freeze``).
    C4   intake routes: every route ``sniff_format`` reads on the bytes holds a drawn row (frozen by ``freeze``).
    C5   scans: every group that has a scan row holds a drawn one; scan = ``scan_params`` set or format png (r4's
         predicate, review r4 NIT-1).
    marker  the deploy-marker row, only when L6's frozen marker file is given (optional input; absent = not applied).
  asserts  (each a refusal): every non-empty cell has exactly k_c rows from step P; every clause satisfied; drawn
           ∩ zh-group scans >= 1; drawn ∩ {pe > 60} >= 1; drawn ∩ stay-whole >= 1; drawn ∩ dense >= 1; drawn ∩
           attachment e-mails >= 1; every route present; 0 of the 332 sha256s; every frozen file's rows are list rows.

SUBCOMMANDS
  freeze  reads the corpus bytes ONCE (intake's own ``sniff_format`` and ``parse_eml``) and the held-out list, and
          writes the local-only frozen candidate files: routes (sha \\t route), attachment e-mails (sha \\t count), the
          332 (sha). Needs PYTHONPATH=src (imports km.ingest).
  derive  PURE over the manifest bytes and the frozen files (no store, no corpus read): writes the sample (local-only,
          rows) and the counts-only cell / clause tables.
  verify  re-derives from a manifest whose file sha256 OR ``promoted_from_sha256`` is the pinned sha and whose files
          digest is the pinned digest (promote() leaves files[] unchanged), and checks set equality with the sample.

The files digest is ``eval/tools/manifest_files_digest.py`` (lane s143-storeread b7a408501, D-556), imported, never
re-implemented.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import importlib.util
import json
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]

SEED = "agentkm-w10-esmoke-r3"
RULE = "docs/plans/session-143/wave-10-pre-reset-plan.md r4 (c9972f3cc) section 7.0.1"
TOOL_NAME = "eval/tools/e_smoke_sample_w10.py"
NAMED_GROUPS = ("en", "ru", "zh", "es", "fa")
OTHER_GROUP = "other"
#: C5's group order (STORE-P section 2's order).
GROUP_ORDER = ("en", "ru", "zh", "es", "fa", "other")
#: C4's route order: every token sniff_format can return, in ASCII order (a route absent from the frame is skipped).
ROUTE_ORDER = tuple(
    sorted(
        (
            "code doc docx eml fodp fods fodt html jpg key md mhtml numbers odp ods odt otp ots ott pages pdf png ppt "
            "pptx rtf txt xls xlsx"
        ).split()
    )
)
EXPECT_ATTACHMENT_PARENTS = 9  # A-S143-1 / D-494
EXPECT_DENSE332 = 332  # STORE-P section 3
CLAUSE_ORDER = ("C1", "C1b", "C2", "C3", "C4", "C5", "marker")

Cell = tuple[str, str, str | None]


class SampleRefused(Exception):
    """A clause or assert failed, or an input is not the one pinned. Always a refusal (exit 3)."""


# ---- shared helpers ----------------------------------------------------------------------------------------------


def _files_digest_fn():
    spec = importlib.util.spec_from_file_location(
        "manifest_files_digest", REPO / "eval/tools/manifest_files_digest.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.files_digest


def files_digest(files: list[Any]) -> str:
    return _files_digest_fn()(files)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(Path(p).read_bytes())


def rank_key(row_sha256: str, seed: str = SEED) -> str:
    """The rank of a row: lower-case hex SHA-256 over UTF-8 of seed + ":" + sha256 (r4 7.0.1)."""
    if (
        len(row_sha256) != 64
        or row_sha256 != row_sha256.lower()
        or any(c not in "0123456789abcdef" for c in row_sha256)
    ):
        raise SampleRefused("a row sha256 is not 64 lower-case hex characters")
    return hashlib.sha256(f"{seed}:{row_sha256}".encode()).hexdigest()


def k_of(n: int) -> int:
    """k_c = max(1, floor(0.10 * n + 0.5)) in integer arithmetic."""
    if n <= 0:
        return 0
    return max(1, (n + 5) // 10)


def cell_of(r: dict) -> Cell:
    g = r.get("group")
    if g not in NAMED_GROUPS and g != OTHER_GROUP:
        raise SampleRefused(
            f"a row carries group {g!r}, not one of {NAMED_GROUPS + (OTHER_GROUP,)}"
        )
    st = r.get("source_type")
    if not isinstance(st, str) or not st:
        raise SampleRefused("a row carries no source_type")
    lang = r.get("language") if g == OTHER_GROUP else None
    return (st, g, lang if isinstance(lang, str) else None)


def cell_label(c: Cell) -> str:
    st, g, lang = c
    return f"{st}/{g}" if g != OTHER_GROUP else f"{st}/{g}/{lang if lang is not None else 'null'}"


def is_scan(r: dict) -> bool:
    return bool(r.get("scan_params")) or r.get("format") == "png"


def pe_over_60(r: dict) -> bool:
    pe = r.get("pe")
    return isinstance(pe, int | float) and not isinstance(pe, bool) and pe > 60


# ---- frozen-file readers -----------------------------------------------------------------------------------------


def read_sha_list(p: Path) -> list[str]:
    """One sha256 per line, sorted, unique, LF (the C1 file's format)."""
    lines = Path(p).read_text(encoding="ascii").splitlines()
    for s in lines:
        if len(s) != 64 or s != s.lower():
            raise SampleRefused(f"{Path(p).name}: a line is not a 64-hex sha256")
    if lines != sorted(set(lines)):
        raise SampleRefused(f"{Path(p).name}: not sorted-unique")
    return lines


def read_sha_tsv(p: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in Path(p).read_text(encoding="ascii").splitlines():
        sha, sep, val = line.partition("\t")
        if not sep or len(sha) != 64 or sha in out:
            raise SampleRefused(f"{Path(p).name}: malformed or duplicate line")
        out[sha] = val
    return out


def read_c2(p: Path, manifest_sha: str) -> list[str]:
    d = json.loads(Path(p).read_text(encoding="utf-8"))
    if d.get("manifest_sha256") != manifest_sha:
        raise SampleRefused("C2 file is stamped with a different manifest sha256")
    return sorted({c["sha256"] for c in d["candidates"] if c.get("primary") is True})


def write_sha_list(p: Path, shas: Iterable[str]) -> str:
    body = "".join(s + "\n" for s in sorted(set(shas)))
    Path(p).write_text(body, encoding="ascii")
    return sha256_bytes(body.encode("ascii"))


def write_sha_tsv(p: Path, m: dict[str, str]) -> str:
    body = "".join(f"{s}\t{m[s]}\n" for s in sorted(m))
    Path(p).write_text(body, encoding="ascii")
    return sha256_bytes(body.encode("ascii"))


# ---- the draw (pure) ---------------------------------------------------------------------------------------------


@dataclass
class Inputs:
    stay_whole: list[str]
    dense: list[str]
    attach: dict[str, int]  # e-mail row sha -> attachment count (only rows with >= 1)
    routes: dict[str, str]  # row sha -> route
    excluded332: list[str]
    marker: list[str] | None = None


@dataclass
class Draw:
    rows: list[tuple[str, dict]]  # (clause, row), rank order
    cells: list[dict[str, Any]]
    clauses: list[dict[str, Any]]
    totals: dict[str, Any] = field(default_factory=dict)


def derive(
    files: list[dict], inp: Inputs, *, seed: str = SEED, disable: Sequence[str] = ()
) -> Draw:
    """The r4 7.0.1 draw. ``disable`` names clauses to skip — TESTS ONLY (each assert must then refuse)."""
    shas = [r["sha256"] for r in files]
    if len(set(shas)) != len(shas):
        raise SampleRefused("the frame carries a duplicate sha256")
    frame = set(shas)
    for name, s in (
        ("stay-whole", inp.stay_whole),
        ("dense", inp.dense),
        ("attachment e-mails", list(inp.attach)),
        ("routes", list(inp.routes)),
        ("marker", inp.marker or []),
    ):
        stray = set(s) - frame
        if stray:
            raise SampleRefused(f"{len(stray)} {name} row(s) are not rows of the list")
    if set(inp.routes) != frame:
        raise SampleRefused("the route file does not cover exactly the list's rows")
    rk = {s: rank_key(s, seed) for s in shas}
    if len(set(rk.values())) != len(rk):
        raise SampleRefused("a rank tie")
    ordered = sorted(files, key=lambda r: rk[r["sha256"]])

    by_cell: dict[Cell, list[dict]] = collections.defaultdict(list)
    for r in ordered:
        by_cell[cell_of(r)].append(r)
    chosen: dict[str, tuple[str, dict]] = {}
    cells: list[dict[str, Any]] = []
    for c in sorted(by_cell, key=lambda c: (c[1], c[0], c[2] or "")):
        members = by_cell[c]
        k = k_of(len(members))
        for r in members[:k]:
            chosen[r["sha256"]] = ("P", r)
        cells.append({"cell": cell_label(c), "group": c[1], "n": len(members), "k": k})
    proportional = set(chosen)

    clauses: list[dict[str, Any]] = []

    def clause(name: str, pred_set: set[str], label: str) -> None:
        cand = [r for r in ordered if r["sha256"] in pred_set]
        in_p = sum(1 for r in cand if r["sha256"] in proportional)
        before = sum(1 for r in cand if r["sha256"] in chosen)
        added = 0
        if name.split()[0] not in disable and before == 0 and cand:
            chosen[cand[0]["sha256"]] = (name, cand[0])
            added = 1
        clauses.append(
            {
                "clause": name,
                "what": label,
                "frame": len(cand),
                "in_proportional": in_p,
                "in_draw_so_far": before,
                "added": added,
                "after": before + added,
            }
        )

    clause("C1", set(inp.stay_whole), "stay-whole set (L5, D-554)")
    clause("C1b", {r["sha256"] for r in files if pe_over_60(r)}, "manifest pe > 60")
    clause("C2", set(inp.dense), "dense-document proxy, L1 primary predicate")
    clause("C3", set(inp.attach), "e-mails with >= 1 attachment by parse_eml")
    present_routes = [rt for rt in ROUTE_ORDER if rt in set(inp.routes.values())]
    unknown = set(inp.routes.values()) - set(ROUTE_ORDER)
    if unknown:
        raise SampleRefused(f"route(s) outside ROUTE_ORDER: {sorted(unknown)}")
    for rt in present_routes:
        clause(f"C4 {rt}", {s for s, v in inp.routes.items() if v == rt}, f"intake route {rt}")
    for g in GROUP_ORDER:
        sc = {r["sha256"] for r in files if r.get("group") == g and is_scan(r)}
        if sc:
            clause(f"C5 {g}", sc, f"scan rows of group {g}")
    if inp.marker is not None:
        clause("marker", set(inp.marker), "deploy-marker row (L6 frozen file)")

    assert_draw(files, inp, cells, proportional, chosen, clauses)

    rows = sorted(chosen.values(), key=lambda cr: rk[cr[1]["sha256"]])
    n_files = len(files)
    by_group = collections.Counter(r.get("group") for _, r in rows)
    frame_group = collections.Counter(r.get("group") for r in files)
    p_group = collections.Counter(chosen[s][1].get("group") for s in proportional)
    attach_docs = sum(inp.attach.get(r["sha256"], 0) for _, r in rows)
    totals = {
        "frame_rows": n_files,
        "cells": len(cells),
        "cells_under_5": sum(1 for c in cells if c["n"] < 5),
        "rows_in_cells_under_5": sum(c["n"] for c in cells if c["n"] < 5),
        "cells_of_one": sum(1 for c in cells if c["n"] == 1),
        "proportional_rows": len(proportional),
        "proportional_share_pct": round(100 * len(proportional) / n_files, 1),
        "clause_added": len(rows) - len(proportional),
        "rows": len(rows),
        "share_pct": round(100 * len(rows) / n_files, 1),
        "attachment_documents_of_drawn_emails": attach_docs,
        "N_documents": len(rows) + attach_docs,
        "by_group": {
            g: {
                "frame": frame_group.get(g, 0),
                "proportional": p_group.get(g, 0),
                "drawn": by_group.get(g, 0),
                "share_pct": round(100 * by_group.get(g, 0) / frame_group[g], 1)
                if frame_group.get(g)
                else None,
            }
            for g in GROUP_ORDER
        },
        "by_route": dict(
            sorted(collections.Counter(inp.routes[r["sha256"]] for _, r in rows).items())
        ),
        "marker_applied": inp.marker is not None,
    }
    return Draw(rows=rows, cells=cells, clauses=clauses, totals=totals)


ASSERT_NAMES = (
    "cells exact k",
    "clauses satisfied",
    "drawn ∩ zh-group scans >= 1",
    "drawn ∩ {pe > 60} >= 1",
    "drawn ∩ stay-whole >= 1",
    "drawn ∩ dense >= 1",
    "drawn ∩ attachment e-mails >= 1",
    "every intake route present",
    "every scan group present",
    "0 of the 332",
)


def assert_draw(
    files: list[dict],
    inp: Inputs,
    cells: list[dict[str, Any]],
    proportional: set[str],
    chosen: dict[str, tuple[str, dict]],
    clauses: list[dict[str, Any]],
) -> None:
    """The r4 7.0.1 output asserts; each failure is a refusal. Independent of the clause code that should satisfy them."""
    by_sha = {r["sha256"]: r for r in files}
    p_by_cell = collections.Counter(cell_label(cell_of(by_sha[s])) for s in proportional)
    for cr in cells:
        if p_by_cell.get(cr["cell"], 0) != cr["k"]:
            raise SampleRefused(
                f"assert failed: cells exact k ({cr['cell']}: {p_by_cell.get(cr['cell'], 0)} != {cr['k']})"
            )
    if set(p_by_cell) - {cr["cell"] for cr in cells}:
        raise SampleRefused("assert failed: cells exact k (a proportional row outside every cell)")
    for cl in clauses:
        if cl["frame"] == 0 or cl["after"] < 1:
            raise SampleRefused(f"assert failed: clauses satisfied ({cl['clause']})")
    drawn = set(chosen)
    rows = [by_sha[s] for s in drawn]
    zh_scans = {r["sha256"] for r in files if r.get("group") == "zh" and is_scan(r)}
    scan_groups = {r.get("group") for r in files if is_scan(r)}
    checks = (
        ("drawn ∩ zh-group scans >= 1", len(drawn & zh_scans) >= 1),
        ("drawn ∩ {pe > 60} >= 1", any(pe_over_60(r) for r in rows)),
        ("drawn ∩ stay-whole >= 1", len(drawn & set(inp.stay_whole)) >= 1),
        ("drawn ∩ dense >= 1", len(drawn & set(inp.dense)) >= 1),
        ("drawn ∩ attachment e-mails >= 1", len(drawn & set(inp.attach)) >= 1),
        ("every intake route present", {inp.routes[s] for s in drawn} == set(inp.routes.values())),
        ("every scan group present", scan_groups <= {r.get("group") for r in rows if is_scan(r)}),
        ("0 of the 332", len(drawn & set(inp.excluded332)) == 0),
    )
    for name, ok in checks:
        if not ok:
            raise SampleRefused(f"assert failed: {name}")


def control_cells(files: list[dict], key: str) -> dict[str, int]:
    """Size-only controls (they do not depend on the rank): r3's cells (source_type, language as written) and
    (source_type, group). Reproduces the review's 92 / 143 and 55 / 119."""
    cnt: collections.Counter = collections.Counter()
    for r in files:
        cnt[(r.get("source_type"), r.get("language") if key == "r3" else r.get("group"))] += 1
    return {"cells": len(cnt), "rows": sum(k_of(n) for n in cnt.values())}


def row_list_body(rows: Iterable[tuple[str, dict]]) -> bytes:
    return "".join(s + "\n" for s in sorted(r["sha256"] for _, r in rows)).encode("ascii")


# ---- I/O -----------------------------------------------------------------------------------------------------------


def load_manifest(path: Path, expect_sha: str) -> tuple[str, dict]:
    raw = Path(path).read_bytes()
    sha = sha256_bytes(raw)
    if sha != expect_sha:
        raise SampleRefused(f"manifest sha256 {sha[:12]} != expected {expect_sha[:12]}")
    return sha, json.loads(raw)


def _check_sha(p: Path, expect: str | None, name: str) -> str:
    got = sha256_file(p)
    if expect is not None and got != expect:
        raise SampleRefused(f"{name} sha256 {got[:12]} != expected {expect[:12]}")
    return got


def load_inputs(ns: argparse.Namespace, manifest_sha: str) -> tuple[Inputs, dict[str, str]]:
    pins = {
        "c1_stay_whole": _check_sha(ns.c1, ns.expect_c1_sha256, "C1"),
        "c2_dense": _check_sha(ns.c2, ns.expect_c2_sha256, "C2"),
        "c3_attachments": _check_sha(ns.c3, ns.expect_c3_sha256, "C3"),
        "c4_routes": _check_sha(ns.c4, ns.expect_c4_sha256, "C4"),
        "x332": _check_sha(ns.x332, ns.expect_x332_sha256, "332"),
    }
    marker = None
    if ns.marker is not None:
        pins["marker"] = _check_sha(ns.marker, ns.expect_marker_sha256, "marker")
        marker = read_sha_list(ns.marker)
    attach = {s: int(v) for s, v in read_sha_tsv(ns.c3).items()}
    if any(v < 1 for v in attach.values()):
        raise SampleRefused("C3 file lists an e-mail with no attachment")
    x332 = read_sha_list(ns.x332)
    if len(x332) != EXPECT_DENSE332:
        raise SampleRefused(f"the 332 file holds {len(x332)} rows")
    inp = Inputs(
        stay_whole=read_sha_list(ns.c1),
        dense=read_c2(ns.c2, manifest_sha),
        attach=attach,
        routes=read_sha_tsv(ns.c4),
        excluded332=x332,
        marker=marker,
    )
    return inp, pins


def cmd_freeze(ns: argparse.Namespace) -> int:
    from km.ingest.eml import parse_eml  # intake's own parser (A-S143-1 method)
    from km.ingest.identify import sniff_format

    msha, data = load_manifest(ns.manifest, ns.expect_manifest_sha256)
    files = data["files"]
    cfg = {
        "intake": {
            "code_extensions": tomllib.loads((REPO / "km.toml").read_text())["intake"][
                "code_extensions"
            ]
        }
    }
    routes: dict[str, str] = {}
    attach: dict[str, int] = {}
    for r in files:
        p = Path(r["path"])
        if sha256_file(p) != r["sha256"]:
            raise SampleRefused("a list file no longer re-hashes to its sha256")
        rt = sniff_format(p, p.suffix.lstrip("."), cfg)
        routes[r["sha256"]] = rt
        if rt == "eml":
            n = len(parse_eml(p).attachments)
            if n:
                attach[r["sha256"]] = n
    if len(attach) != EXPECT_ATTACHMENT_PARENTS:
        raise SampleRefused(
            f"{len(attach)} attachment-bearing e-mails, A-S143-1 says {EXPECT_ATTACHMENT_PARENTS}"
        )
    ho_raw = Path(ns.heldout).read_bytes()
    if sha256_bytes(ho_raw) != ns.expect_heldout_sha256:
        raise SampleRefused("held-out list sha256 mismatch")
    x332 = sorted(
        {
            e["sha256"]
            for e in json.loads(ho_raw)["entries"]
            if str(e.get("reason", "")).startswith("the 332 dense PDFs")
        }
    )
    if len(x332) != EXPECT_DENSE332:
        raise SampleRefused(f"held-out list names {len(x332)} of the 332")
    out = Path(ns.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pins = {
        "c3_attachments": write_sha_tsv(
            out / "C3-ATTACH-EML-6a9110da.tsv", {s: str(n) for s, n in attach.items()}
        ),
        "c4_routes": write_sha_tsv(out / "C4-ROUTES-6a9110da.tsv", routes),
        "x332": write_sha_list(out / "X332-6a9110da.sha256list", x332),
    }
    summary = {
        "manifest_sha256": msha,
        "heldout_sha256": ns.expect_heldout_sha256,
        "routes": dict(sorted(collections.Counter(routes.values()).items())),
        "attachment_parents": len(attach),
        "attachments": sum(attach.values()),
        "x332": len(x332),
        "frozen_sha256": pins,
    }
    print(json.dumps(summary, indent=1))
    return 0


def _draw_from_ns(ns: argparse.Namespace, data: dict, msha: str) -> tuple[Draw, dict[str, str]]:
    inp, pins = load_inputs(ns, msha)
    return derive(data["files"], inp), pins


def cmd_derive(ns: argparse.Namespace) -> int:
    msha, data = load_manifest(ns.manifest, ns.expect_manifest_sha256)
    files = data["files"]
    draw, pins = _draw_from_ns(ns, data, msha)
    dig = files_digest(files)
    body = row_list_body(draw.rows)
    row_list_sha = sha256_bytes(body)
    sample = {
        "manifest_sha256": msha,
        "files_digest": dig,
        "seed": SEED,
        "rule": RULE,
        "tool": TOOL_NAME,
        "inputs_sha256": pins,
        "row_list_sha256": row_list_sha,
        "N_documents": draw.totals["N_documents"],
        "rows": [
            {"sha256": r["sha256"], "path": r["path"], "clause": c, "cell": cell_label(cell_of(r))}
            for c, r in draw.rows
        ],
    }
    counts = {
        "what": "P0a e-Smoke sample, counts only (LANE.09): the figure of record for P5 (D-549)",
        "manifest_sha256": msha,
        "files_digest": dig,
        "seed": SEED,
        "rule": RULE,
        "tool": TOOL_NAME,
        "inputs_sha256": pins,
        "row_list_sha256": row_list_sha,
        "controls": {
            "r3_cells": control_cells(files, "r3"),
            "source_type_x_group": control_cells(files, "group"),
        },
        "totals": draw.totals,
        "cells": draw.cells,
        "clauses": draw.clauses,
    }
    if ns.out_sample:
        Path(ns.out_sample).write_text(
            json.dumps(sample, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
        Path(ns.out_sample).with_suffix(".sha256list").write_bytes(body)
    if ns.out_counts:
        Path(ns.out_counts).write_text(
            json.dumps(counts, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    print(
        json.dumps(
            {"totals": draw.totals, "row_list_sha256": row_list_sha, "files_digest": dig}, indent=1
        )
    )
    return 0


def cmd_verify(ns: argparse.Namespace) -> int:
    """Re-derive after promotion: the manifest read may be the promoted file (header rewritten, files[] kept)."""
    raw = Path(ns.manifest).read_bytes()
    data = json.loads(raw)
    sample_raw = Path(ns.sample).read_bytes()
    if sha256_bytes(sample_raw) != ns.expect_sample_sha256:
        raise SampleRefused("the sample file is not the pinned one (sample sha256 differs)")
    sample = json.loads(sample_raw)
    for key, want_v in (("seed", SEED), ("rule", RULE), ("tool", TOOL_NAME)):
        if sample.get(key) != want_v:
            raise SampleRefused(f"the sample's {key} is not this tool's")
    pinned = sample["manifest_sha256"]
    fsha = sha256_bytes(raw)
    if fsha != pinned and data.get("promoted_from_sha256") != pinned:
        raise SampleRefused("the manifest is neither the pinned file nor promoted from it")
    if fsha != pinned and data.get("staging") is not False:
        raise SampleRefused("a non-pinned manifest that is not a promoted (staging false) file")
    dig = files_digest(data["files"])
    if dig != sample["files_digest"]:
        raise SampleRefused("files digest differs from the pinned sample's: files[] changed")
    draw, pins = _draw_from_ns(ns, data, pinned)
    if sample.get("inputs_sha256") != pins:
        raise SampleRefused("the sample's inputs_sha256 is not the frozen inputs verify read")
    derived = {r["sha256"]: (c, r) for c, r in draw.rows}
    for row in sample["rows"]:
        hit = derived.get(row.get("sha256"))
        if hit is not None and (
            row.get("path") != hit[1]["path"]
            or row.get("clause") != hit[0]
            or row.get("cell") != cell_label(cell_of(hit[1]))
        ):
            raise SampleRefused(
                "a sample row's path, clause or cell differs from the manifest's / the draw's"
            )
    got = {r["sha256"] for _, r in draw.rows}
    want = {r["sha256"] for r in sample["rows"]}
    if got != want:
        raise SampleRefused(
            f"re-derived set differs: {len(got - want)} extra, {len(want - got)} missing"
        )
    if sha256_bytes(row_list_body(draw.rows)) != sample["row_list_sha256"]:
        raise SampleRefused("row-list sha256 differs")
    print(f"VERIFIED: {len(got)} rows, set equal, row_list_sha256 {sample['row_list_sha256']}")
    return 0


def _add_inputs(ap: argparse.ArgumentParser) -> None:
    for name in ("c1", "c2", "c3", "c4", "x332"):
        ap.add_argument(f"--{name}", type=Path, required=True)
        ap.add_argument(f"--expect-{name}-sha256", required=True)
    ap.add_argument("--marker", type=Path)
    ap.add_argument("--expect-marker-sha256")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--manifest", type=Path, required=True)
    f.add_argument("--expect-manifest-sha256", required=True)
    f.add_argument("--heldout", type=Path, required=True)
    f.add_argument("--expect-heldout-sha256", required=True)
    f.add_argument("--out-dir", type=Path, required=True)
    d = sub.add_parser("derive")
    d.add_argument("--manifest", type=Path, required=True)
    d.add_argument("--expect-manifest-sha256", required=True)
    _add_inputs(d)
    d.add_argument("--out-sample", type=Path)
    d.add_argument("--out-counts", type=Path)
    v = sub.add_parser("verify")
    v.add_argument("--manifest", type=Path, required=True)
    v.add_argument("--sample", type=Path, required=True)
    v.add_argument("--expect-sample-sha256", required=True)
    _add_inputs(v)
    ns = ap.parse_args(argv)
    if ns.cmd != "freeze" and (ns.marker is None) != (ns.expect_marker_sha256 is None):
        ap.error("--marker and --expect-marker-sha256 go together")
    try:
        return {"freeze": cmd_freeze, "derive": cmd_derive, "verify": cmd_verify}[ns.cmd](ns)
    except SampleRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
