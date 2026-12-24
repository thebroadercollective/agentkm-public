"""OI-11 / W8-4 session-98 step 3, row 2 — the READOUT PACKET.

    python -m ocr_bakeoff.scorecard --derive <candidate derive json> [--derive ...] \
        [--claim-bound <claim-bound json>] [--tables <json>] [--armb <json>] \
        --out-json <json> --out-md <md>

This module ASSEMBLES. It computes no bound, re-derives no comparator and decides nothing: it
reads the candidate ``derive --kind candidate`` outputs, the ``claim_bound`` output and the two
report-only diagnostic JSONs, and lays them out in the order the owner's packet is
pre-registered to take (step-3 plan §6, owner decision 1, chat 2026-09-19).

**No verdict token appears in either output** — not ``PASS``, ``FAIL``, ``FLIP`` or ``NO-FLIP``.
A diagnostic is not a gate (D-IMPL-278 decision 1) and a scorecard is not a decision: §6's items
3 and 5 (the rule, and what each answer costs) are the CONTROLLER's prose in the owner message
precisely because they carry the decision vocabulary this instrument may not print. Items 0, 1,
2 and 4 are here, and a unit test greps for the tokens.

The packet's ORDER, pre-registered (§6):

0. the table and figure diagnostics, labelled report-only, with their biases;
1. the GATED set as the pin binds it, beside the one-line COMPUTED statement of what the gated
   bars do not read;
2. the report-only readings beside them, never substituting for them;
4. the honest limitation, restated from the pin.

**The reach line is COMPUTED, never asserted** (§2.2, §6, round-2 finding N1): the gated
populations' page ids are read from the committed pilot jsonls, P4a's from the committed
``p4a-pages.jsonl``, and the §5.9(i) near-blank ids are derived by
:func:`ocr_bakeoff.derive.near_blank_page_ids` from the frozen leg the pinned
``ceilings/runaway.json`` cell names. The three intersections in the sentence are whatever
those files say today.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from ocr_bakeoff.derive import near_blank_page_ids

REPO_ROOT = Path(__file__).resolve().parents[3]
PILOT_DIR = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "pilot"
P4A_PAGES = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "p4a-pages.jsonl"

#: The three GATED populations of the §2.2 table. `rep-p3-en`'s CER bar is report-only by owner
#: decision D1 (c), but its runaway classes are gated, so the set belongs to the gated reach.
GATED_POPULATIONS = ("rep-p3-ru", "rep-p2-light", "rep-p3-en")
#: The §5.9(ii) dense-list exemplar named in the plan's reach statement.
DENSE_LIST_EXEMPLAR = "e3b8d244699c-0008"

#: §6 item 4, restated from the pin rather than discovered at the readout.
LIMITATIONS = (
    "The gated set carries no real-scan CER bar (rep-p3-en is report-only by owner decision "
    "D1 (c)) and no claim bar (report-only by the pin's own admissibility rule, "
    "report_only_reason base_rate).",
    "The RU ratio bar does not separate the one known-different arm on record at its operating "
    "scale: the E6 round-1b 27B candidate reads a ratio of 1.283 against the 1.4 bar (the "
    "value as eval/reports/session-97/w8-4/step2b/probes/construct_d.txt:2 states it; plan §3 "
    "rounds it to 1.28). It separates at the disqualification scale only.",
    "ratio_max's 1.4 and the claim bar's 0.01 are pre-registered CONVENTIONS, not measured "
    "noise floors (D-IMPL-253): surviving one is not evidence.",
    "Every diagnostic in section 0 is REPORT-ONLY and carries no bound, no threshold and no "
    "km.strata_gates row (D-IMPL-278 decision 1).",
)


# --------------------------------------------------------------------------- page sets


def _page_ids(path: Path) -> list[str]:
    """Page ids of one committed jsonl, header rows (``_header``) skipped."""
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("_header") or not row.get("page_id"):
            continue
        ids.append(str(row["page_id"]))
    return ids


def reach() -> dict[str, Any]:
    """The COMPUTED statement of what the gated bars do not read (§2.2, §6, owner decision 1).

    Three intersections, each computed from committed files by page id:
    gated ∩ P4a, gated ∩ the §5.9(i) near-blank set, and whether the §5.9(ii) dense-list
    exemplar lies in a gated set. The sentence is rendered FROM the numbers, so it cannot drift
    away from them.
    """
    by_set = {name: set(_page_ids(PILOT_DIR / f"{name}.jsonl")) for name in GATED_POPULATIONS}
    gated: set[str] = set().union(*by_set.values())
    p4a = set(_page_ids(P4A_PAGES))
    near_blank = near_blank_page_ids()
    nb_ids = set(near_blank["page_ids"])

    p4a_inside = sorted(gated & p4a)
    nb_inside = sorted(gated & nb_ids)
    exemplar_sets = sorted(name for name, ids in by_set.items() if DENSE_LIST_EXEMPLAR in ids)
    statement = (
        "No gated BAR reads table structure, figure boxes or abstention recall — the gated "
        "bars read text CER and the runaway count only. "
        f"{len(nb_inside)} of the {len(nb_ids)} near-blank (§5.9(i)) pages lie inside the gated "
        f"sets, while {len(p4a_inside)} of the {len(p4a)} P4a table pages and the §5.9(ii) "
        f"dense-list exemplar {DENSE_LIST_EXEMPLAR} "
        f"({'in ' + ', '.join(exemplar_sets) if exemplar_sets else 'in no gated set'}) "
        "move a gated bar only through their text CER."
    )
    return {
        "gated_populations": list(GATED_POPULATIONS),
        "gated_pages": len(gated),
        "gated_pages_by_set": {name: len(ids) for name, ids in by_set.items()},
        "p4a_pages": len(p4a),
        "p4a_inside_gated": len(p4a_inside),
        "p4a_page_ids_inside_gated": p4a_inside,
        "near_blank_pages": len(nb_ids),
        "near_blank_inside_gated": len(nb_inside),
        "near_blank_page_ids_inside_gated": nb_inside,
        "near_blank_source": near_blank,
        "dense_list_exemplar": {
            "page_id": DENSE_LIST_EXEMPLAR,
            "in_gated_sets": exemplar_sets,
            "inside_gated": bool(exemplar_sets),
        },
        "sources": {
            "gated_sets": [
                str((PILOT_DIR / f"{n}.jsonl").relative_to(REPO_ROOT)) for n in GATED_POPULATIONS
            ],
            "p4a": str(P4A_PAGES.relative_to(REPO_ROOT)),
        },
        "statement": statement,
        "computed": "by page-id intersection, never asserted (round-2 finding N1)",
    }


# ------------------------------------------------------------------------------- rows


def _sha256(path: str | None) -> str | None:
    """The sha256 of one input file, so a promoted or hand-edited input is traceable.

    The scorecard is an ASSEMBLER and trusts the `status` its inputs carry (review round 1,
    NOTE 9). It cannot re-derive them — that would be a second scoring path — so it records
    what it was handed.
    """
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _optional(path: str | None, what: str) -> dict[str, Any]:
    """A diagnostic produced by another lane's tool: present and read, or explicitly ABSENT.

    An absent reading is a MARKER, never an empty dict and never a zero: "this reading was not
    produced" and "this reading is nil" are different facts.
    """
    if not path:
        return {
            "present": False,
            "absent": True,
            "path": None,
            "reason": f"no --{what} was given; the reading is not in this packet",
            "status": "report_only",
        }
    p = Path(path)
    if not p.is_file():
        return {
            "present": False,
            "absent": True,
            "path": str(p),
            "reason": f"--{what} names a file that does not exist",
            "status": "report_only",
        }
    return {
        "present": True,
        "absent": False,
        "path": str(p),
        "status": "report_only",
        "reading": json.loads(p.read_text(encoding="utf-8")),
    }


def _bar_row(bar: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """One packet row: bar, population, reading, label, status, trust label."""
    return {
        "bar": bar["bar"],
        "population": bar["population"],
        "form": bar.get("form"),
        "reading": bar.get("reading"),
        "ratio": bar.get("ratio"),
        "delta": bar.get("delta"),
        "comparator": bar.get("comparator"),
        "label": bar.get("label"),
        "label_withheld_reason": bar.get("label_withheld_reason"),
        "status": bar.get("status"),
        "status_reason": bar.get("status_reason"),
        "status_is_override": bar.get("status_is_override", False),
        "status_downgraded_by_comparability": bar.get("status_downgraded_by_comparability", False),
        "trust_label": report.get("trust_label"),
        "source": report.get("run"),
        # Fold F3 (round-1 MAJOR 1 (i)): the bar's own population includes the pages the hybrid
        # FELL BACK on, i.e. pages `km-ocr` transcribed. Carried beside every row so the reading
        # is never shown without the fraction that shapes it. Report-only; no bar, no verdict.
        "dots_fallback_n": bar.get("dots_fallback_n"),
        "dots_fallback_fraction": bar.get("dots_fallback_fraction"),
        "dots_fallback_population": bar.get("dots_fallback_population"),
        "m_cand_dots_only": bar.get("m_cand_dots_only"),
        "m_cand_dots_only_pages": bar.get("m_cand_dots_only_pages"),
    }


def _pct(value: Any) -> str:
    """A fraction as a percentage — or, for an UNMARKED population, its own `unknown …` string."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return f"{value * 100:.1f}%"
    return str(value) if value is not None else "—"


def _pooling_limitation(pooling: dict[str, Any]) -> str:
    """§6 item 4, COMPUTED per set — the honest limitation of every CER reading in the packet.

    Not a constant in :data:`LIMITATIONS`: the fraction is a property of the legs this packet
    assembled, and a sentence that named one from memory would be the records-rule failure the
    reach line was already rewritten to avoid.
    """
    if not pooling:
        return (
            "Fallback pages: no candidate leg in this packet published a dots_fallback reading "
            "(the legs predate the hybrid_route mark)."
        )
    per_set = "; ".join(
        f"{name} {_pct(block.get('dots_fallback_fraction'))}"
        + (
            ""
            if block.get("m_cand_dots_only") is None
            else f" (m_cand_dots_only {block['m_cand_dots_only']:.6g} over "
            f"{block.get('m_cand_dots_only_pages')} pages)"
        )
        for name, block in sorted(pooling.items())
    )
    return (
        "Pages the hybrid FELL BACK on — transcribed by the incumbent km-ocr because the dots "
        "layout was unusable — are POOLED into the candidate's scored population and into "
        "m_cand, so every CER reading here converges on m_inc as dots degrades. Fallback "
        f"fraction per set: {per_set}. The companion medians exclude those pages and carry no "
        "bound (D-IMPL-278 decision 1)."
    )


def _withheld_row(report: dict[str, Any]) -> dict[str, Any]:
    """A VOID or unread leg contributes a WITHHELD row — never a number in its place (§2.8)."""
    return {
        "bar": f"{report.get('set')} — every bar",
        "population": {"set": report.get("set")},
        "reading": None,
        "label": None,
        "status": "withheld",
        "status_reason": (
            "the leg is VOID (§2.8)"
            if report.get("void")
            else "no page of the leg carried a scorable silver reading"
        ),
        "void_reasons": report.get("void_reasons") or [],
        "trust_label": report.get("trust_label"),
        "source": report.get("run"),
    }


def _claim_row(bound: dict[str, Any], path: str) -> dict[str, Any]:
    candidate = bound.get("candidate") or {}
    void = bool(candidate.get("void"))
    return {
        "bar": "claim differential (light pairs)",
        "population": {
            "tier": bound.get("tier"),
            "variant": bound.get("variant_read_for_the_bound"),
            "pairs_in_headline": (candidate.get("reading") or {}).get("pairs_in_headline"),
        },
        "form": "absdelta",
        "reading": candidate.get("recall_strict"),
        "delta": candidate.get("delta_vs_r_inc"),
        "comparator": {
            "r_inc": bound.get("r_inc"),
            "bound": bound.get("bound"),
            "tolerance": bound.get("tolerance"),
            "source": path,
        },
        "label": candidate.get("classification"),
        "status": "withheld" if void else "report_only",
        "status_reason": (
            "the candidate claim arm is VOID (§2.8): no classification is taken"
            if void
            else (
                "REPORT-ONLY by the pin's own admissibility rule "
                f"(report_only_reason: {bound.get('report_only_reason')}); and by OI-432, the "
                "~0.09 base rate is the extractor's own non-reproducibility, so this reading "
                "cannot be read as facts kept or lost"
            )
        ),
        "void_reasons": candidate.get("void_reasons") or [],
        "trust_label": "T-G2 claim differential (machine)",
        "source": path,
    }


def build(
    derive_reports: list[tuple[str, dict[str, Any]]],
    *,
    claim_bound: tuple[str, dict[str, Any]] | None = None,
    tables: str | None = None,
    armb: str | None = None,
) -> dict[str, Any]:
    gated: list[dict[str, Any]] = []
    report_only: list[dict[str, Any]] = []
    withheld: list[dict[str, Any]] = []
    throughput: list[dict[str, Any]] = []
    wer: list[dict[str, Any]] = []
    hard_pages: list[dict[str, Any]] = []

    pooling: dict[str, Any] = {}

    for path, report in derive_reports:
        if report.get("kind") != "candidate":
            raise ValueError(f"{path}: not a --kind candidate report ({report.get('kind')!r})")
        if report.get("reading_withheld") or not report.get("bars"):
            withheld.append(_withheld_row(report))
        for bar in report.get("bars") or []:
            row = _bar_row(bar, report)
            (gated if row["status"] == "gated" else report_only).append(row)
        pooling.update(report.get("dots_fallback_by_set") or {})
        throughput.append({"set": report.get("set"), **(report.get("throughput") or {})})
        wer.append({"set": report.get("set"), **(report.get("wer") or {})})
        recovery = report.get("near_blank_recovery") or {}
        hard_pages.append(
            {
                "set": report.get("set"),
                "reading": "recovered_chars on the §5.9(i) near-blank pages, silver as denominator",
                # A leg whose PACK holds none of the §5.9(i) pages reads `not_applicable`, not
                # a denominator of 16 with nothing in it (review round 2, finding 3).
                "applicable": recovery.get("applicable"),
                "not_applicable_reason": recovery.get("not_applicable_reason"),
                "pack_read": recovery.get("pack_read"),
                "reachable_denominator": recovery.get("reachable_denominator"),
                "unscorable_silver": recovery.get("unscorable_silver"),
                "pages_read": recovery.get("pages_read"),
                "pages_not_covered": recovery.get("pages_not_covered"),
                "median_recovered_fraction": recovery.get("median_recovered_fraction"),
                "per_page": recovery.get("per_page"),
                "status": recovery.get("status"),
                "status_reason": recovery.get("status_reason"),
            }
        )

    if claim_bound is not None:
        report_only.append(_claim_row(claim_bound[1], claim_bound[0]))

    return {
        "kind": "scorecard",
        "generated_utc": datetime.datetime.now(datetime.UTC).isoformat(),
        "packet_order": [
            "0 diagnostics (tables, figures) — report-only, biases beside every number",
            "1 the gated set as the pin binds it, with the computed reach statement",
            "2 the report-only readings beside them, never substituting for them",
            "4 the honest limitation, restated from the pin",
        ],
        "packet_order_note": (
            "§6 items 3 and 5 (the rule, and what each answer costs) are the controller's prose "
            "in the owner message: they carry the decision vocabulary this instrument may not "
            "print, and no instrument output may carry a verdict token."
        ),
        "section_0_diagnostics": {
            "tables": _optional(tables, "tables"),
            "armb": _optional(armb, "armb"),
            "note": (
                "These are this window's evidence about hard content. Both are REPORT-ONLY, "
                "carry no bound and are never pooled with each other (P4a is attribution over "
                "the incumbent-and-candidate legs; P4b is labelled synthetic)."
            ),
        },
        "section_1_gated": {
            "reach": reach(),
            "rows": gated,
            "withheld": withheld,
        },
        "section_2_report_only": {
            "rows": report_only,
            "throughput": throughput,
            "wer": wer,
            "hard_pages": hard_pages,
        },
        # Fold F3: keyed, so a reader can quote the fraction BY KEY instead of off the prose.
        "fallback_pooling": pooling,
        "section_4_limitations": [*LIMITATIONS, _pooling_limitation(pooling)],
        "sources": {
            "derive": [{"path": path, "sha256": _sha256(path)} for path, _ in derive_reports],
            "claim_bound": (
                {"path": claim_bound[0], "sha256": _sha256(claim_bound[0])} if claim_bound else None
            ),
            "tables": {"path": tables, "sha256": _sha256(tables)},
            "armb": {"path": armb, "sha256": _sha256(armb)},
            "note": (
                "this packet ASSEMBLES: it trusts the `status` and `label` its inputs carry and "
                "re-derives nothing, so every input is recorded by sha256"
            ),
        },
    }


# --------------------------------------------------------------------------- markdown


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _population(row: dict[str, Any]) -> str:
    pop = row.get("population") or {}
    bits = [f"{k}={v}" for k, v in pop.items() if v is not None]
    return ", ".join(bits) or "—"


def _rows_table(rows: list[dict[str, Any]]) -> list[str]:
    out = [
        "| bar | population | reading | dots fallback | m_cand dots-only | label | status "
        "| trust |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        n_fb = row.get("dots_fallback_n")
        if n_fb is None:
            fallback = "—"
        elif isinstance(n_fb, str):
            # an UNMARKED or empty population: the count IS the explanation — print it once
            fallback = n_fb
        else:
            fallback = f"{_fmt(n_fb)} ({_pct(row.get('dots_fallback_fraction'))})"
        out.append(
            f"| {row['bar']} | {_population(row)} | {_fmt(row.get('reading'))} "
            f"| {fallback} | {_fmt(row.get('m_cand_dots_only'))} "
            f"| {'withheld' if row.get('label_withheld_reason') else _fmt(row.get('label'))} "
            f"| {_fmt(row.get('status'))} "
            f"| {_fmt(row.get('trust_label'))} |"
        )
    if len(out) == 2:
        out.append("| _(no row)_ | — | — | — | — | — | — | — |")
    return out


def to_markdown(packet: dict[str, Any]) -> str:
    lines: list[str] = [
        "# OI-11 / W8-4 step 3 — readout packet",
        "",
        f"Generated {packet['generated_utc']}. Numbers and provenance only: this packet "
        "carries no verdict token, and a diagnostic is not a gate (D-IMPL-278 decision 1).",
        "",
        "## 0. Table and figure diagnostics (REPORT-ONLY)",
        "",
        packet["section_0_diagnostics"]["note"],
        "",
    ]
    for name in ("tables", "armb"):
        block = packet["section_0_diagnostics"][name]
        if block["present"]:
            lines.append(f"- **{name}**: read from `{block['path']}`.")
        else:
            lines.append(f"- **{name}**: **absent** — {block['reason']}.")
    section1 = packet["section_1_gated"]
    lines += [
        "",
        "## 1. The gated set, as the pin binds it",
        "",
        f"**What the gated bars do NOT read (computed):** {section1['reach']['statement']}",
        "",
        f"Computed by page-id intersection over {section1['reach']['gated_pages']} gated pages: "
        f"P4a inside {section1['reach']['p4a_inside_gated']} of "
        f"{section1['reach']['p4a_pages']}; near-blank inside "
        f"{section1['reach']['near_blank_inside_gated']} of "
        f"{section1['reach']['near_blank_pages']}.",
        "",
        *_rows_table(section1["rows"]),
        "",
    ]
    if section1["withheld"]:
        lines += ["**Withheld readings (§2.8):**", ""]
        for row in section1["withheld"]:
            reasons = "; ".join(row.get("void_reasons") or []) or row["status_reason"]
            lines.append(f"- `{row['bar']}` — {reasons}")
        lines.append("")
    lines += [
        "## 2. The report-only readings, beside them and never substituting for them",
        "",
        *_rows_table(packet["section_2_report_only"]["rows"]),
        "",
        "### Throughput (report-only, never in the breach budget)",
        "",
    ]
    for row in packet["section_2_report_only"]["throughput"]:
        lines.append(
            f"- `{row.get('set')}`: {_fmt(row.get('pages_per_hour'))} pages/hour at width "
            f"{_fmt(row.get('width'))}"
            + (
                f" — withheld: {row['pages_per_hour_withheld_reason']}"
                if row.get("pages_per_hour_withheld_reason")
                else ""
            )
        )
    lines += ["", "### WER (report-only)", ""]
    for row in packet["section_2_report_only"]["wer"]:
        lines.append(
            f"- `{row.get('set')}`: median {_fmt(row.get('median'))} over "
            f"{_fmt(row.get('pages_with_wer'))} pages"
        )
    lines += ["", "### Hard pages — §5.9(i) recovered characters (report-only)", ""]
    for row in packet["section_2_report_only"]["hard_pages"]:
        if row.get("applicable") is False:
            lines.append(
                f"- `{row.get('set')}`: **not applicable** — {row.get('not_applicable_reason')}"
            )
            continue
        lines.append(
            f"- `{row.get('set')}`: {len(row.get('pages_read') or [])} of a reachable "
            f"{_fmt(row.get('reachable_denominator'))} near-blank page(s) read "
            f"(pack `{row.get('pack_read')}`, "
            f"{len(row.get('unscorable_silver') or [])} unscorable silver), median recovered "
            f"fraction {_fmt(row.get('median_recovered_fraction'))}, "
            f"{len(row.get('pages_not_covered') or [])} not covered by this leg"
        )
    lines += ["", "## 4. The honest limitation, restated from the pin", ""]
    lines += [f"- {item}" for item in packet["section_4_limitations"]]
    lines += [
        "",
        f"_{packet['packet_order_note']}_",
        "",
    ]
    return "\n".join(lines)


# ------------------------------------------------------------------------------- cli


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="ocr_bakeoff.scorecard",
        description=(
            "Assemble the step-3 readout packet from the candidate derive outputs, the claim "
            "bound and the report-only diagnostics. It assembles; it decides nothing."
        ),
    )
    ap.add_argument(
        "--derive",
        action="append",
        required=True,
        help="a `derive --kind candidate` output (repeatable, one per population)",
    )
    ap.add_argument("--claim-bound", default=None, help="the claim_bound output JSON")
    ap.add_argument("--tables", default=None, help="the tables.py report-only JSON")
    ap.add_argument("--armb", default=None, help="the armb.py report-only JSON")
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--out-md", required=True)
    args = ap.parse_args(argv)

    reports = [(p, json.loads(Path(p).read_text(encoding="utf-8"))) for p in args.derive]
    bound = None
    if args.claim_bound:
        bound = (
            args.claim_bound,
            json.loads(Path(args.claim_bound).read_text(encoding="utf-8")),
        )
    try:
        packet = build(reports, claim_bound=bound, tables=args.tables, armb=args.armb)
    except ValueError as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 2

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(packet, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    out_md = Path(args.out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(to_markdown(packet), encoding="utf-8")
    print(f"wrote {out_json}")
    print(f"wrote {out_md}")
    print(f"  {packet['section_1_gated']['reach']['statement']}")
    print(
        f"  gated rows {len(packet['section_1_gated']['rows'])}, "
        f"withheld {len(packet['section_1_gated']['withheld'])}, "
        f"report-only rows {len(packet['section_2_report_only']['rows'])}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
