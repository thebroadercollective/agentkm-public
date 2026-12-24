"""Reference-authoring pack builder (PREREG-oi258 §3). Writes TEXT-BEARING packs under <out>/ (a gitignored local-only/ dir)
and prints a counts-only index (page ids + sha256s) for the committed record.

  R-A   (S1, S1b, S2): the exact pdftotext transcript as numbered lines + the captured raster; the agent returns line ids.
  C1    (canary): a second, blind R-A pack for the C1 pages (separate run id; the two runs never see each other).
  R-B   (S3): the raster ONLY; the agent transcribes. The packet carries NO OCR text, no document sha and no host path —
        rb_packet_clean() is the mechanism — and each R-B/C2 packet is a SELF-CONTAINED directory <out>/<run>/<packet_id>/
        {packet.json, <packet_id>.png (a hash-verified copy of the captured raster), rubric-transcribe.md}; the opaque-id ->
        page map is <out>/rb-map.json, which no agent receives.
  C2    (canary): R-B-style packs for the C2 pages (scan-sim pages with an exact reference) — R-B's measured miss rate.

Usage (after the PREREG tag; the packs are inputs to the authoring dispatch, not readings):
  PYTHONPATH=src:eval/tools python -m oi258.packs --freeze <p03_freeze.json> --capture-sha <p04_capture.sha256> \
      --out <lane>/local-only/packs
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from pathlib import Path

from oi258.match import normalise

PACK_VERSION = "oi258-pack-v1"
CAPTURE = Path("/srv/km/derived-w9a-capture")
PREP = Path("/home/user/source/corpus-prep")
RUBRIC_SEGMENT = Path("eval/packs/oi258/rubric-segment.md")
RUBRIC_TRANSCRIBE = Path("eval/packs/oi258/rubric-transcribe.md")
RB_KEYS = {
    "pack_version",
    "run",
    "packet_id",
    "raster_file",
    "raster_sha256",
    "rubric_file",
    "rubric_sha256",
    "output_contract",
}
LEAK_MIN = 20  # an OCR line of >= 20 normalised characters must not occur in any R-B packet string


def sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def scan_transcripts() -> dict[str, Path]:
    out: dict[str, Path] = {}
    for man, tdir in (
        ("scan-manifest.json", "scan-transcripts"),
        ("zh-scan-manifest.json", "zh-scan-transcripts"),
    ):
        for d in json.loads((PREP / man).read_text())["documents"]:
            out[d["output_sha256"]] = PREP / tdir / Path(d["output_filename"]).stem
    return out


def capture_shas(sha_list: Path) -> dict[str, str]:
    return {
        ln.split("  ", 1)[1]: ln.split("  ", 1)[0] for ln in sha_list.read_text().splitlines() if ln
    }


def raster_of(page_id: str, shas: dict[str, str]) -> tuple[Path, str]:
    d, p = page_id.split(":")
    rel = f"rasters/{d}/{p}.png"
    path = CAPTURE / rel
    want = shas[rel]
    if sha_file(path) != want:
        raise SystemExit(f"REFUSE: raster {rel} does not hash to its capture line")
    return path, want


def ra_pack(
    page_id: str, stratum: str, run: str, transcript: Path, raster: tuple[Path, str]
) -> dict:
    lines = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    return {
        "pack_version": PACK_VERSION,
        "run": run,
        "page_id": page_id,
        "stratum": stratum,
        "raster_path": str(raster[0]),
        "raster_sha256": raster[1],
        "transcript_path": str(transcript),
        "transcript_sha256": sha_file(transcript),
        "transcript_lines": [{"id": i, "text": t} for i, t in enumerate(lines)],
        "rubric_path": str(RUBRIC_SEGMENT),
        "rubric_sha256": sha_file(RUBRIC_SEGMENT),
        "output_contract": "R-A: {page_id, entries:[{entry_id, kind, line_ids}], prose_line_ids} — line ids only, no text",
    }


def packet_id(run: str, page_id: str) -> str:
    """OPAQUE id (r3 MINOR-2): reveals neither the document nor the page; the map lives in <out>/rb-map.json, never in a packet."""
    return hashlib.sha256(f"oi258|{run}|{page_id}".encode()).hexdigest()[:16]


def rb_pack(pid_opaque: str, run: str, raster_sha: str) -> dict:
    return {
        "pack_version": PACK_VERSION,
        "run": run,
        "packet_id": pid_opaque,
        "raster_file": f"{pid_opaque}.png",
        "raster_sha256": raster_sha,
        "rubric_file": RUBRIC_TRANSCRIBE.name,
        "rubric_sha256": sha_file(RUBRIC_TRANSCRIBE),
        "output_contract": "R-B: {packet_id, entries:[{entry_id, kind, text}], prose:[str]}",
    }


def rb_packet_clean(packet: dict, ocr_markdown: str) -> list[str]:
    """The non-model guard that an R-B packet carries no OCR text (a reference copied from the OCR output is circular)."""
    errs = []
    if set(packet) != RB_KEYS:
        errs.append(f"R-B packet keys {sorted(packet)} != whitelist")
    raw = " ".join(str(v) for v in packet.values())
    # the *_sha256 values are CONTENT hashes of the files in the packet's own directory, not a document identity
    named = " ".join(str(v) for k, v in packet.items() if not k.endswith("_sha256"))
    if re.search(r"[0-9a-f]{64}|/srv/|derived-w9a-capture|corpus-prep|local-only", named):
        errs.append("a document sha or a host path is visible in the R-B packet")
    blob = normalise(raw)
    for ln in ocr_markdown.splitlines():
        n = normalise(ln)
        if len(n) >= LEAK_MIN and n in blob:
            errs.append("OCR text found in the R-B packet")
            break
    return errs


def build(
    freeze: dict, shas: dict[str, str], out: Path, pagetext_root: Path = CAPTURE / "pagetext"
) -> dict:
    trans = scan_transcripts()
    index: dict[str, list[dict]] = {"R-A": [], "C1": [], "R-B": [], "C2": []}

    def write(run: str, pack: dict) -> None:
        f = out / run / (pack["page_id"].replace(":", "_") + ".json")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(pack, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        index[run].append({"page_id": pack["page_id"], "sha256": sha_file(f)})

    for stratum in ("S1", "S1b", "S2"):
        for pid in freeze["page_lists"][stratum]:
            d, p = pid.split(":")
            write(
                "R-A",
                ra_pack(pid, stratum, "R-A", trans[d] / f"{int(p)}.txt", raster_of(pid, shas)),
            )
    for pid in freeze["canaries"]["C1_resegment"]:
        d, p = pid.split(":")
        write(
            "C1", ra_pack(pid, "S1", "C1-blind", trans[d] / f"{int(p)}.txt", raster_of(pid, shas))
        )
    rb_map: dict[str, str] = {}
    for run, ids in (
        ("R-B", freeze["page_lists"]["S3"]),
        ("C2", freeze["canaries"]["C2_blind_transcribe"]),
    ):
        for pid in ids:
            d, p = pid.split(":")
            raster, rsha = raster_of(pid, shas)
            opaque = packet_id(run, pid)
            pack = rb_pack(opaque, "R-B" if run == "R-B" else "C2-blind", rsha)
            md = json.loads((pagetext_root / d / f"{p}.json").read_text())["markdown"] or ""
            errs = rb_packet_clean(pack, md)
            if errs:
                raise SystemExit(f"REFUSE {pid}: {errs}")
            # a SELF-CONTAINED directory: packet.json + the raster copy under its opaque name + the rubric — all an agent gets
            pdir = out / run / opaque
            pdir.mkdir(parents=True, exist_ok=True)
            png = pdir / pack["raster_file"]
            shutil.copyfile(raster, png)
            if sha_file(png) != rsha:
                raise SystemExit(f"REFUSE {pid}: raster copy does not hash equal")
            shutil.copyfile(RUBRIC_TRANSCRIBE, pdir / RUBRIC_TRANSCRIBE.name)
            f = pdir / "packet.json"
            f.write_text(json.dumps(pack, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            rb_map[opaque] = pid
            index[run].append({"page_id": pid, "packet_id": opaque, "sha256": sha_file(f)})
    (out / "rb-map.json").write_text(json.dumps(rb_map, indent=1, sort_keys=True) + "\n")
    return {
        "pack_version": PACK_VERSION,
        "counts": {k: len(v) for k, v in index.items()},
        "packs": index,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--freeze", type=Path, required=True)
    ap.add_argument("--capture-sha", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    if "local-only" not in a.out.parts:
        raise SystemExit(
            "REFUSE: packs are text-bearing; --out must be under a local-only/ directory"
        )
    res = build(json.loads(a.freeze.read_text()), capture_shas(a.capture_sha), a.out)
    print(json.dumps(res, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
