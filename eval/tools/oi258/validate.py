"""Post-tag validation of the AUTHORED references (PREREG-oi258 §3, §6.3). Tag-gated like the reading.

Agent outputs live at <outputs>/<run>/<page_id with ':' -> '_'>.json for R-A and C1, and <outputs>/<run>/<opaque packet_id>.json
for R-B and C2 (packs.packet_id). This step:
  * R-A / C1: check.check_ra against the PACK's transcript lines, and the transcript file re-hashed equal to the pack's
    transcript_sha256 (the byte-equality mechanism: the reference's characters ARE the transcript's); entries rebuilt from
    line ids; the structure check against the transcript's own list-block count.
  * R-B / C2: check.check_rb.
  * writes validated references <refs>/<stratum>/<page>.json for the reading (R-A + R-B only; canaries are scored here).
  * canaries: C1 entry-count agreement + boundary F1 (sets of line-id sets); C2 = R-B-style recall of the R-A entries
    (coverage >= THETA in the blind transcription) — R-B's measured miss rate on SCAN-SIM damage (real-scan rate unmeasured).
  * the known-worse REFERENCE arm: every frozen page carrying lane O's single-line Fable silver must FAIL the structure check.
Prints a COUNTS-ONLY summary (no text).
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from oi258 import check, match
from oi258.packs import packet_id
from oi258.reading import tag_gate

CAPTURE = Path("/srv/km/derived-w9a-capture")
VERBATIM_MIN = 20


def _fname(pid: str) -> str:
    return pid.replace(":", "_") + ".json"


def boundary_f1(a: dict, b: dict) -> float | None:
    sa = {frozenset(e["line_ids"]) for e in a["entries"]}
    sb = {frozenset(e["line_ids"]) for e in b["entries"]}
    if not sa and not sb:
        return None
    inter = len(sa & sb)
    return round(2 * inter / (len(sa) + len(sb)), 4)


def rb_recall(ref_entries: list[tuple[str, str]], rb: dict) -> tuple[int, int]:
    pg = match.grams(
        match.normalise("\n".join(e["text"] for e in rb["entries"]) + "\n" + "\n".join(rb["prose"]))
    )
    hit = sum(
        1 for _, t in ref_entries if (c := match.coverage(t, pg)) is not None and c >= match.THETA
    )
    return hit, len(ref_entries)


def silver_arm(freeze: dict, packs: Path, silver_root: Path = Path("eval/silver")) -> dict:
    silver = {p.stem: p for p in silver_root.glob("ocr-*/silver/*.md")}
    n = fails = 0
    for st in ("S1", "S1b", "S2"):
        for pid in freeze["page_lists"][st]:
            d, p = pid.split(":")
            s = silver.get(f"{d[:12]}-{p}")
            if s is None or "\n" in s.read_text(encoding="utf-8").strip():
                continue
            pack = json.loads((packs / "R-A" / _fname(pid)).read_text())
            block = check.block_count("\n".join(x["text"] for x in pack["transcript_lines"]))
            if block < check.STRUCT_BLOCK_MIN:
                continue
            n += 1
            fails += int(not check.structure_ok(1, block))
    return {"single_line_silver_pages_with_block_ge_8": n, "fail_structure_check": fails}


def _verbatim(rb: dict, pid: str, capture_root: Path, label: str) -> Counter:
    """REPORT-ONLY tell (r3 MINOR-2c): R-B entries whose normalised text equals a normalised OCR line of that page (>= 20
    chars). A blind transcription that reproduces the OCR's own lines verbatim is the circular known-worse case."""
    d, p = pid.split(":")
    f = capture_root / "pagetext" / d / f"{p}.json"
    md = (json.loads(f.read_text()).get("markdown") or "") if f.is_file() else ""
    ocr = {n for n in (match.normalise(ln) for ln in md.splitlines()) if len(n) >= VERBATIM_MIN}
    c: Counter = Counter()
    for e in rb["entries"]:
        n = match.normalise(e["text"])
        if len(n) >= VERBATIM_MIN:
            c[f"{label}:entries_ge_20"] += 1
            c[f"{label}:verbatim_ocr_line"] += int(n in ocr)
    return c


def validate(
    freeze: dict, packs: Path, outputs: Path, refs: Path, meta: dict, capture_root: Path = CAPTURE
) -> dict:
    summary: Counter = Counter()
    ra_out: dict[str, dict] = {}
    ra_ents: dict[str, list[tuple[str, str]]] = {}
    for st in ("S1", "S1b", "S2"):
        for pid in freeze["page_lists"][st]:
            pack = json.loads((packs / "R-A" / _fname(pid)).read_text())
            tpath = Path(pack["transcript_path"])
            if hashlib.sha256(tpath.read_bytes()).hexdigest() != pack["transcript_sha256"]:
                raise SystemExit(f"REFUSE {pid}: transcript bytes changed since the pack was built")
            lines = [x["text"] for x in pack["transcript_lines"]]
            of = outputs / "R-A" / _fname(pid)
            if not of.is_file():
                summary[f"{st}:missing_output"] += 1
                continue
            out = json.loads(of.read_text())
            if check.check_ra(out, lines, pid):
                summary[f"{st}:invalid"] += 1
                continue
            ents, prose = check.ra_entries(out, lines)
            if not check.structure_ok(len(ents), check.block_count("\n".join(lines))):
                summary[f"{st}:structure_fail"] += 1
                continue
            ra_out[pid], ra_ents[pid] = out, ents
            summary[f"{st}:valid"] += 1
            _write_ref(refs, st, pid, ents, prose, meta)
    verbatim = Counter()
    for pid in freeze["page_lists"]["S3"]:
        opaque = packet_id("R-B", pid)
        of = outputs / "R-B" / f"{opaque}.json"
        if not of.is_file():
            summary["S3:missing_output"] += 1
            continue
        out = json.loads(of.read_text())
        if check.check_rb(out, opaque):
            summary["S3:invalid"] += 1
            continue
        summary["S3:valid"] += 1
        verbatim.update(_verbatim(out, pid, capture_root, "S3"))
        _write_ref(
            refs, "S3", pid, [(e["kind"], e["text"]) for e in out["entries"]], out["prose"], meta
        )
    c1 = []
    for pid in freeze["canaries"]["C1_resegment"]:
        of = outputs / "C1" / _fname(pid)
        if pid in ra_out and of.is_file():
            pack = json.loads((packs / "C1" / _fname(pid)).read_text())
            o = json.loads(of.read_text())
            if not check.check_ra(o, [x["text"] for x in pack["transcript_lines"]], pid):
                c1.append(
                    {
                        "count_equal": len(o["entries"]) == len(ra_out[pid]["entries"]),
                        "f1": boundary_f1(ra_out[pid], o),
                    }
                )
    hit = tot = 0
    for pid in freeze["canaries"]["C2_blind_transcribe"]:
        opaque = packet_id("C2", pid)
        of = outputs / "C2" / f"{opaque}.json"
        if pid in ra_ents and of.is_file():
            o = json.loads(of.read_text())
            if not check.check_rb(o, opaque):
                h, t = rb_recall(ra_ents[pid], o)
                hit, tot = hit + h, tot + t
                verbatim.update(_verbatim(o, pid, capture_root, "C2"))
    return {
        "counts": dict(sorted(summary.items())),
        "C1_pages": len(c1),
        "C1_count_equal": sum(1 for x in c1 if x["count_equal"]),
        "C1_boundary_f1": [x["f1"] for x in c1],
        "C2_entries": tot,
        "C2_recovered": hit,
        "C2_rb_miss_rate_on_scan_sim": round(1 - hit / tot, 4) if tot else None,
        "C2_transfer_note": "measured on scan-sim damage; the real-scan (S3) miss rate is UNMEASURED",
        "known_worse_reference_arm": silver_arm(freeze, packs),
        "verbatim_ocr_tell_report_only": dict(sorted(verbatim.items())),
    }


def _write_ref(
    refs: Path, st: str, pid: str, ents: list[tuple[str, str]], prose: list[str], meta: dict
) -> None:
    m = meta.get(pid, {})
    f = refs / st / _fname(pid)
    f.parent.mkdir(parents=True, exist_ok=True)
    body = {"page_id": pid, "stratum": st, "entries": [list(e) for e in ents], "prose": prose, **m}
    f.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--freeze", type=Path, required=True)
    ap.add_argument("--packs", type=Path, required=True)
    ap.add_argument("--outputs", type=Path, required=True)
    ap.add_argument("--refs", type=Path, required=True)
    ap.add_argument(
        "--meta",
        type=Path,
        required=True,
        help="committed page meta: {page_id: {tier, route, language, twin_sha256}}",
    )
    a = ap.parse_args()
    tag_gate(a.repo)
    if "local-only" not in a.refs.parts:
        raise SystemExit(
            "REFUSE: references are text-bearing; --refs must be under a local-only/ directory"
        )
    res = validate(
        json.loads(a.freeze.read_text()), a.packs, a.outputs, a.refs, json.loads(a.meta.read_text())
    )
    print(json.dumps(res, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
