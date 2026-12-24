# fa-scope-ing-r2: the 48 pinned renders (OI-868, PREREG r2.2)

The read uses the 48 images whose sha256 are pinned in `render-image-sha256.txt` (that file's own sha256 is pinned in
`eval/tools/fa_ocr_route.py`, `IMAGE_PINS_SHA256`). The images are NOT committed (about 131 MB): they live under the
author's run root, `/home/user/km-runs/s147/prereset/oi868/pack/build/render/` (`ocr-fa/rpNN.png`, `ocr-en/rpNN.png`),
and `--pages` points at that directory. The runner refuses any missing or differing image before any call
(PREREG sections 5 and 13).

How they were made (session 147, 2026-12-10; byte-identical copies of the tools in
`eval/reports/session-147/oi868-r2/tools-src/`):

1. `authored_r2.py` (the authored Persian and English strings) and `compose_r2.py` (the deterministic composer: plan
   rp01-rp24, text-free SVG pictures, faces rotated) write `pages-r2.jsonl` and the HTML sources
   (`compose-r2.out` in the evidence directory records the run).
2. The pages are rendered to A4 PNG and scanned by `eval/tools/render_scan_sim.py --tier light|medium --language
   fa|en`, seed 20261210 (medium: rp05, rp10, rp14, rp19, rp22); twins share basename, tier and dpi.
3. `sha256sum ocr-*/rp*.png > render-image-sha256.txt`.

A re-render that does not reproduce the pinned bytes is a PACK REPAIR (PREREG section 13: allowed, reviewed, only
before a km-ocr Persian number exists; it re-pins and re-reads dots).
