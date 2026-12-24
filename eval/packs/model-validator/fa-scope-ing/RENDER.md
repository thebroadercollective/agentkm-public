# fa-scope-ing renders — runlines (made ONCE at the sitting, before run A; both runs use the same images)

No image is committed (binary, and the medium scan tier is not byte-reproducible: FA-23 section 5). The runner writes
the HTML sources; the renders below turn them into the images each leg reads; every leg header records the sha256 of
every image it read, and A and B must show the same sha256s (PREREG section 6). Nothing here touches the network:
Chrome runs with `--disable-remote-fonts --disable-background-networking`, the sources reference no external asset, and
the scan simulator runs with `--no-netns` (unprivileged namespaces are not permitted in this LXC; zh-scope p-ocr/RENDER.md).
A one-page-per-kind trial ran on 2026-11-17 (`eval/reports/session-142/lanes/ing2-inst/b11/probes/render-check.out`):
the fa page embedded Noto Naskh Arabic, the figure and the scan read right to left.

Run from the checkout root with the agentkm venv; `R` is a scratch directory OUTSIDE the checkout (never under
`~/source/corpus-prep`).

```bash
R=/path/to/scratch/fa-ing-render; rm -rf "$R"; mkdir -p "$R"
python eval/tools/fa_ing_probe_pack.py write-sources --out "$R/src"     # 54 HTML files; prints the scan seed 20268598
ZH=$PWD/eval/packs/model-validator/zh-scope/p-visual/sources
CH="google-chrome --headless --disable-gpu --no-sandbox --disable-remote-fonts --disable-background-networking"
```

## 1. Visual pages (P-VISUAL-FA): 30 PNGs `pv-NN-{fa,en,ru}.png` at 200 dpi

```bash
mkdir -p "$R/visual" && cd "$R/visual"
for n in 01 02 03 04 05 06 07 08 09 10; do
  $CH --no-pdf-header-footer --print-to-pdf="pv-$n-fa.pdf" "file://$R/src/visual-fa/pv-$n-fa.html"
  for lang in en ru; do
    $CH --no-pdf-header-footer --print-to-pdf="pv-$n-$lang.pdf" "file://$ZH/page-$n-$lang.html"
  done
  for lang in fa en ru; do pdftoppm -f 1 -l 1 -r 200 -png -singlefile "pv-$n-$lang.pdf" "pv-$n-$lang"; done
done
ls pv-*.png | wc -l                                  # expect 30
pdffonts pv-01-fa.pdf | grep -c NotoNaskhArabic      # expect >= 1 (a fa page without a Noto Arabic face is invalid)
cd -
```

## 2. OCR pages (P-OCR-FA): `ocr-{fa,en}/fa_ing_pNN.png`, scan-simulated, seed 20268598

Two invocations, one per language, with the SAME basenames, so a page and its English twin draw the same tier and dpi.
Launch the simulator from a scratch cwd: its degradation library writes a cache of full-size images into the current
directory (FA-23 F-10; seen again in the trial).

```bash
for lang in fa en; do
  mkdir -p "$R/scan-$lang"/{scans,transcripts,pages,cwd} "$R/ocr-$lang"
  ( cd "$R/scan-$lang/cwd" && /home/user/source/corpus-prep/.venv/bin/python3 "$OLDPWD/eval/tools/render_scan_sim.py" \
      --source-dir "$R/src/ocr-$lang" --output-dir "$R/scan-$lang/scans" \
      --transcripts-dir "$R/scan-$lang/transcripts" --manifest "$R/scan-$lang/scan-manifest.json" \
      --page-png-dir "$R/scan-$lang/pages" --emit-page-pngs --page-cap 1 --seed 20268598 --no-netns --all )
  for n in 01 02 03 04 05 06 07 08 09 10; do cp "$R/scan-$lang/pages/fa_ing_p$n/1.png" "$R/ocr-$lang/fa_ing_p$n.png"; done
done
ls "$R"/ocr-fa/*.png "$R"/ocr-en/*.png | wc -l      # expect 20
```

Expected tiers (the renderer's pure function; the self-test line `FA-ING C2 SCAN SEED`): light 7, medium 3, no heavy or
severe; p01, p09 and p10 medium. The simulator's own transcripts are NOT the reference (the reference is the authored
text, PREREG section 4) and are never read.

## 3. Figure cards (P-FIGURE-FA): `fig-{fa,en}/ff-NN.png`

```bash
for lang in fa en; do
  mkdir -p "$R/fig-$lang"
  for f in "$R/src/fig-$lang"/*.html; do
    $CH --hide-scrollbars --window-size=760,340 --screenshot="$R/fig-$lang/$(basename "$f" .html).png" "file://$f"
  done
done
ls "$R"/fig-fa/*.png "$R"/fig-en/*.png | wc -l      # expect 24
```

## 4. The legs then read

`visual --images "$R/visual"`, `ocr --pages "$R"` (it reads `ocr-fa/` and `ocr-en/` under it), `figure --images "$R"`
(it reads `fig-fa/` and `fig-en/` under it).
