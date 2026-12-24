# P-VISUAL renders — runline and verification status

The page images are NOT committed (binary, per-run, reproducible). Render them from the
committed `sources/*.html` immediately before the sitting, into a scratch directory, and
point `zh_probe_pack.py visual --images <dir>` at it.

The runner expects exactly `pv-NN-{zh,en,ru}.png` for `NN` = `01`…`10` — the `page_id` from
`pages.jsonl` plus the language. Note the source files are `page-NN-<lang>.html` and the
renders are `pv-NN-<lang>.png`: the rename is what the runline below does.

## Runline

```bash
mkdir -p /tmp/zh-visual && cd /tmp/zh-visual
PACK=eval/packs/model-validator/zh-scope
for n in 01 02 03 04 05 06 07 08 09 10; do
  for lang in zh en ru; do
    google-chrome --headless --disable-gpu --no-sandbox \
      --disable-remote-fonts --disable-background-networking \
      --no-pdf-header-footer --print-to-pdf="pv-$n-$lang.pdf" \
      "file://$PWD/$PACK/p-visual/sources/page-$n-$lang.html"     # use an ABSOLUTE file:// path
    pdftoppm -f 1 -l 1 -r 200 -png -singlefile "pv-$n-$lang.pdf" "pv-$n-$lang"
  done
done
ls pv-*.png | wc -l    # expect 30
```

200 dpi is the pipeline's own page-render resolution (`km.toml [ocr].dpi`,
`km.ingest.parse` page images), so the probe embeds an image of the same kind the pipeline
embeds.

## Locality

`render_scan_sim.py` wraps Chrome in `unshare --net` as belt-and-braces. **Unprivileged user
namespaces are not permitted in this LXC** (`unshare: Operation not permitted`, measured
2026-09-02), so the runline above omits it. `--disable-remote-fonts` and
`--disable-background-networking` still apply, and the sources reference no external asset:
they are self-contained HTML with an inline `<style>` block and a local font stack
(`Noto Serif CJK SC`, installed — 37 `:lang=zh` faces present). Nothing leaves the host.

## Verification status (2026-09-02, this lane)

| step | status |
|---|---|
| `google-chrome --headless --print-to-pdf` on `page-01-zh.html` | **VERIFIED** — 1-page PDF, 107 kB |
| Han glyphs render (not tofu) | **VERIFIED** — `pdftotext` reads back the three zh sentences verbatim |
| the same on `page-01-ru.html` | **VERIFIED** — Cyrillic reads back verbatim |
| `pdftoppm -r 200 -png -singlefile` | **VERIFIED** — 62 kB PNG produced |
| the remaining 27 renders | **NOT RUN** — same toolchain, same template; run the loop above before the sitting |
| `unshare --net` isolation | **NOT AVAILABLE** on this host (see Locality) |
