"""OI-433 L17 synthetic re-test (R-145-36): the HEADER-FAULT probe (D-1030 addendum, point 3). REPORT-ONLY.

    python -m oi433_l17syn.headerfaults --pack-root <pack A root> [--pack-root <pack B root>]

The question: can a reader DAMAGE a header on a merged-row page, leave every body row right, and have the switch make
the page worse — out of sight of the body terms? The probe writes thirteen header emissions (the exact header and
twelve faults: a header row span dropped, moved, widened, deepened, given to a column group, written with a redundant
cell, alone or with a second fault that keeps the grid rectangular) for every scanned page that has a header row span
— the gated pages of the ``both`` shape with their BODY row spans not written, and the header-only pages — sends each
through the two production writers and reads the pair with the kit's scorer. Counts only.

It answers for these emissions and no others: what the real reader writes is not known before the run. The rule does
not rest on it (the header-changed pages have a term of their own, with a synthesized known-worse); the probe says
what rate of harm that term should expect from a reader that is merely careless with headers.

No model, no network, no database. Byte-deterministic.
"""

from __future__ import annotations

import argparse
import html as html_mod
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from oi433_l17syn import pack as pack_mod
from oi433_l17syn import score

Cell = list[Any]  # [row, col, rowspan, colspan, text]

FAULTS = (
    "exact",
    "drop_first_span",
    "drop_last_span",
    "drop_all_but_one",
    "span_on_group",
    "span_moved",
    "span_too_wide",
    "drop_first_span_and_last_leaf",
    "drop_last_span_and_first_leaf",
    "drop_all_spans_and_as_many_leaves",
    "redundant_cell_under_span",
    "span_one_row_deeper",
    "span_shifted_one_column",
)


def _html(t: dict[str, Any], cells: list[Cell], hdr: int) -> str:
    rows: dict[int, list[Cell]] = {r: [] for r in range(t["n_rows"])}
    for c in cells:
        rows[c[0]].append(c)
    out = ["<table>"]
    for r in range(t["n_rows"]):
        if r == 0 and hdr:
            out.append("<thead>")
        if r == hdr:
            out.append("<tbody>")
        out.append(
            "<tr>"
            + "".join(
                "<td"
                + (f' rowspan="{c[2]}"' if c[2] > 1 else "")
                + (f' colspan="{c[3]}"' if c[3] > 1 else "")
                + f">{html_mod.escape(c[4], quote=False)}</td>"
                for c in sorted(rows[r], key=lambda c: c[1])
            )
            + "</tr>"
        )
        if hdr and r == hdr - 1:
            out.append("</thead>")
    out.append("</tbody></table>")
    return "".join(out)


def flat_body(truth_row: dict[str, Any]) -> tuple[list[Cell], int]:
    """The page's cells with every BODY row span written flat (the merged cell once, its covered rows empty)."""
    hdr = truth_row["truth"]["header_rows"]
    cells = [list(c) for c in truth_row["cells"]]
    extra: list[Cell] = []
    for c in cells:
        if c[2] > 1 and c[0] >= hdr:
            extra += [[c[0] + k, c[1], 1, c[3], ""] for k in range(1, c[2])]
            c[2] = 1
    return cells + extra, hdr


def fault(cells: list[Cell], hdr: int, kind: str) -> list[Cell] | None:
    """The cells with one header fault written in; ``None`` = this table has nothing for the fault to act on."""
    cells = [list(c) for c in cells]
    spans = sorted((c for c in cells if c[0] < hdr and c[2] > 1), key=lambda c: c[1])
    if kind == "exact":
        return cells
    if not spans:
        return None
    first, last = spans[0], spans[-1]
    group = next((c for c in cells if c[0] == 0 and c[3] > 1), None)
    leaves = sorted(
        (c for c in cells if hdr > 1 and c[0] == hdr - 1 and c[2] == 1), key=lambda c: c[1]
    )
    if kind == "drop_first_span":
        first[2] = 1
    elif kind == "drop_last_span":
        last[2] = 1
    elif kind == "drop_all_but_one":
        for c in spans[1:]:
            c[2] = 1
    elif (
        kind == "span_on_group"
    ):  # a column group's header given the row span, its leaves not written
        if group is None:
            return None
        group[2] = hdr
        cells = [
            c for c in cells if not (0 < c[0] < hdr and group[1] <= c[1] < group[1] + group[3])
        ]
    elif kind == "span_moved":  # the row span sits on the neighbouring group's last column instead
        if group is None:
            return None
        col = group[1] + group[3] - 1
        leaf = next((c for c in cells if c[0] == hdr - 1 and c[1] == col), None)
        if leaf is None:
            return None
        first[2] = 1
        group[3] -= 1
        cells = [c for c in cells if c is not leaf]
        cells += [[0, col, hdr, 1, leaf[4]], [hdr - 1, first[1], 1, 1, ""]]
    elif kind == "span_too_wide":  # one row span cell swallows the next one
        if len(spans) < 2 or first[1] + first[3] != spans[1][1]:
            return None
        first[3] += spans[1][3]
        cells = [c for c in cells if c is not spans[1]]
    elif kind == "drop_first_span_and_last_leaf":
        if not leaves:
            return None
        first[2] = 1
        cells = [c for c in cells if c is not leaves[-1]]
    elif kind == "drop_last_span_and_first_leaf":
        if not leaves:
            return None
        last[2] = 1
        cells = [c for c in cells if c is not leaves[0]]
    elif kind == "drop_all_spans_and_as_many_leaves":
        if len(leaves) <= len(spans):
            return None
        for c in spans:
            c[2] = 1
        gone = {id(c) for c in leaves[-len(spans) :]}
        cells = [c for c in cells if id(c) not in gone]
    elif kind == "redundant_cell_under_span":
        cells.append([first[0] + 1, first[1], 1, first[3], ""])
    elif (
        kind == "span_one_row_deeper"
    ):  # the span reaches into the body; the body cell under it is not written
        first[2] += 1
        cells = [c for c in cells if not (c[0] == hdr and first[1] <= c[1] < first[1] + first[3])]
    elif kind == "span_shifted_one_column":  # the row span and its right neighbour swap columns
        nb = next((c for c in cells if c[0] == first[0] and c[1] == first[1] + first[3]), None)
        if nb is None or nb[2] != 1 or nb[3] != first[3]:
            return None
        first[2], nb[2] = 1, first[2]
        for u in cells:
            if first[0] < u[0] < hdr and nb[1] <= u[1] < nb[1] + nb[3]:
                u[1] = first[1] + (u[1] - nb[1])
    else:
        raise ValueError(kind)
    return cells


def probe_lines(pack_roots: list[Path]) -> list[str]:
    from km.evalx.ocr_normalize import html_table_to_gfm, html_table_to_grid_gfm

    truth: dict[tuple[str, int], dict[str, Any]] = {}
    for root in pack_roots:
        truth.update(pack_mod.load_truth(root))
    out = [
        "L17SYN HEADER FAULTS (report-only): thirteen header emissions on every scanned page with a header row span, "
        "the body written with no row span, through the two production writers; packs "
        + json.dumps(sorted({t["pack"] for t in truth.values()}))
    ]
    total: Counter[str] = Counter()
    for name, klass, shape in (
        ("gated pages with a spanned header", "body", "both"),
        ("header-only pages", "header", None),
    ):
        for kind in FAULTS:
            c: Counter[str] = Counter()
            for _key, row in sorted(truth.items()):
                t = row["truth"]
                if row["tier"] == "clean" or t["klass"] != klass or (shape and t["shape"] != shape):
                    continue
                cells, hdr = flat_body(row)
                m = fault(cells, hdr, kind)
                if m is None:
                    c["no place for the fault"] += 1
                    continue
                h = _html(t, m, hdr)
                legacy = html_table_to_gfm(h)
                p = score.pair(t, {"legacy": legacy, "grid": html_table_to_grid_gfm(h) or legacy})
                c["pages"] += 1
                if not p["acted_any"]:
                    c["not changed by the switch"] += 1
                    continue
                where = (
                    "changed in the header alone" if p["acted_header"] else "changed in the body"
                )
                c[where] += 1
                if not p["scored"]:
                    c[f"{where}, unscored"] += 1
                    continue
                bad = p["grid"] == "worse" or p["wrong_fill"]
                c[f"{where}, scored, grid {p['grid']}"] += 1
                c[f"{where}, HARMED (worse, or a wrong fill)"] += bad
                if kind != "exact":
                    total[f"{where}: scored"] += 1
                    total[f"{where}: harmed"] += bad
            out.append(
                f"L17SYN HEADER FAULT {name}, {kind}: " + json.dumps(dict(sorted(c.items())))
            )
    out.append(
        "L17SYN HEADER FAULTS TOTAL over the twelve faults, both page kinds: pages the switch changed in the header "
        f"alone and the scorer could read {total['changed in the header alone: scored']}, of them harmed "
        f"{total['changed in the header alone: harmed']}; pages a fault made the switch change in the body "
        f"{total['changed in the body: scored']}, of them harmed {total['changed in the body: harmed']}"
    )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--pack-root", type=Path, action="append", required=True)
    a = ap.parse_args(argv)
    print("\n".join(probe_lines(a.pack_root)))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
