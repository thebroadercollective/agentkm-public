"""Add the 25 scan-converted rows to eval/real/corpus/manifest.json.

Rules are the rubric's (docs/progress/wave-6b-phase2-manifest-rubric.md §7/§8), not mine:
genre of the SCANNED ORIGINAL decides source_type ("genre over container"); language is
null pre-OCR and NEVER inferred from a filename (that error is OI-43).
"""

import hashlib
import json
import pathlib

SCAN_DIR = pathlib.Path("/home/user/source/corpus-prep/scan-converted")
MF = pathlib.Path("/home/user/source/agentkm/eval/real/corpus/manifest.json")

# rubric §7, keyed on the ORIGINAL's genre
SOURCE_TYPE = {
    "GOST-56066-2014": "standard",
    "crypto_en_rfc2104-hmac": "standard",
    "crypto_en_sha-fips180-4": "standard",
    "EPAImportRequirements": "techdoc",
    "Nicky-Romero-Kickstart-2-Manual": "techdoc",
    "energy_ru_govt-energy-report": "paper",
    "energy_ru_ran-energy-forecast": "paper",
    "week-1-slides": "textbook",
}  # everything else: Wikipedia/news scans -> html
TIER = {"standard": 1, "techdoc": 2, "textbook": 2, "paper": 3, "html": 4, "other": 4}
CRAWL = {
    "energy_ru_govt-energy-report.pdf",
    "crypto_ru_caesar-cipher-wikipedia.png",
}  # rubric §5 #11/#12

scan_mf = {
    d["output_filename"]: d
    for d in json.loads((SCAN_DIR.parent / "scan-manifest.json").read_text())["documents"]
}
mf = json.loads(MF.read_text())
mf["files"] = [f for f in mf["files"] if f.get("provenance") != "scan-converted"]

rows = []
for p in sorted(SCAN_DIR.iterdir()):
    if p.name.startswith("."):
        continue
    s = scan_mf[p.name]
    stem = pathlib.Path(s["source_basename"]).stem
    st = SOURCE_TYPE.get(stem, "html")
    rows.append(
        {
            "path": str(p),
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "source_type": st,
            "implied_authority_tier": TIER[st],
            "stage": "crawl" if p.name in CRAWL else "walk",
            "provenance": "scan-converted",
            "format": p.suffix.lstrip("."),
            "language": None,  # unknowable pre-OCR — resolved after the OCR stage
            "lang_confidence": None,
            "pages": s["pages_emitted"],
            "scanned_pages": s["pages_emitted"],  # every page of a scan is scanned, by construction
            "scan_of": s["source_basename"],
            "scan_params": {
                # `.get`, not `[k]`: the OI-175 applied-tier / fallback keys exist only
                # on rows written by a post-`c9662e5a` render. A missing key is `None`
                # ("this render kept no record"), which is NOT the `[]` that a modern
                # render writes for "measured, no page fell back". OI-288 / ruling S72 #1.
                k: s.get(k)
                for k in (
                    "dpi",
                    "degradation_tier",
                    "native_page_count",
                    "capped",
                    "seed",
                    "output_kind",
                    "tier_applied",
                    "degrade_fallback_pages",
                )
            },
        }
    )

mf["files"].extend(rows)
mf["scan_rows_pending"] = False
mf["scan_rows_pending_note"] = (
    "RESOLVED 2026-07-15: the D8 regeneration landed (25/25, 309 pages) and the scan rows are "
    "present. Classified per rubric §7 by the genre of the scanned ORIGINAL; language is null "
    "pre-OCR by design."
)
files = mf["files"]
mf["summary"]["documents"] = len(files)
mf["summary"]["crawl"] = sum(1 for f in files if f["stage"] == "crawl")
mf["summary"]["walk"] = sum(1 for f in files if f["stage"] == "walk")
by = {}
for f in files:
    by[f["source_type"]] = by.get(f["source_type"], 0) + 1
mf["summary"]["by_source_type"] = dict(sorted(by.items()))
MF.write_text(json.dumps(mf, indent=2, ensure_ascii=False) + "\n")

shas = [f["sha256"] for f in files]
assert len(set(shas)) == len(shas), "DUPLICATE sha256 — one file would silently no-op at intake"
assert all(pathlib.Path(f["path"]).is_file() for f in files), "manifest path does not exist"
print(f"files: {len(files)}  crawl: {mf['summary']['crawl']}  walk: {mf['summary']['walk']}")
print("by_source_type:", mf["summary"]["by_source_type"])
print("sha256 unique:", len(set(shas)), "/", len(shas))
