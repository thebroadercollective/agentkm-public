# P-OCR renders — runline, seed, and verification status

Ten zh pages, degraded through the committed, seeded scan simulator
`eval/tools/render_scan_sim.py`, exactly as the RU leg did (session 61). The degraded page
image is what `km-ocr` transcribes; the **transcript is `pdftotext` on the same PDF the
raster came from**, so it is exact by construction — there is no alignment problem to solve
afterwards.

> ⚠ **Run it with the corpus-prep interpreter.** `augraphy` (8.2.6 + opencv) lives in
> `/home/user/source/corpus-prep/.venv`, and `render_scan_sim.py:82-85` says so in its own
> docstring: **do NOT add augraphy to agentkm's runtime deps.** If someone has already
> pip-installed it into `agentkm/.venv`, that is runtime-deps drift and should be reverted.

## Runline (a NEW seed; `--page-cap 1`; nothing pre-existing is touched)

```bash
PACK=$PWD/eval/packs/model-validator/zh-scope
OUT=/tmp/zh-ocr; rm -rf $OUT; mkdir -p $OUT/{scans,transcripts,pages,ready}

/home/user/source/corpus-prep/.venv/bin/python3 eval/tools/render_scan_sim.py \
  --source-dir      "$PACK/p-ocr/sources" \
  --output-dir      "$OUT/scans" \
  --transcripts-dir "$OUT/transcripts" \
  --manifest        "$OUT/scan-manifest.json" \
  --page-png-dir    "$OUT/pages" \
  --emit-page-pngs \
  --page-cap 1 \
  --seed 20260902 \
  --no-netns \
  --all
```

* **`--seed 20260902`** is new (the RU leg used `20260830`, the standing default is
  `DEFAULT_SEED`). Tier and DPI are per-document pure functions of `(seed, basename)`, so a
  new seed re-rolls the degradation tiers WITHOUT disturbing any committed scan.
* **`--page-cap 1`** — every source is one page (verified below), and the probe wants ten
  independent pages, not one ten-page document.
* **`--no-netns`** — unprivileged user namespaces are not permitted in this LXC
  (`unshare: Operation not permitted`, measured 2026-09-02). The flag exists on the tool and
  is verified present.
* **Every path is under `/tmp`.** Never point `--output-dir` / `--transcripts-dir` at
  `~/source/corpus-prep`: that tree holds hand-placed, unreproducible data, and this probe has
  no business writing into it.

Then map the tool's output to the names the runner expects — `po-NN.png` and `po-NN.txt`,
the `page_id` from `pages.jsonl`:

```bash
for i in 01 02 03 04 05 06 07 08 09 10; do
  cp "$OUT/pages/zh_probe_p$i/1.png"        "$OUT/ready/po-$i.png"
  cp "$OUT/transcripts/zh_probe_p$i/1.txt"  "$OUT/ready/po-$i.txt"
done
ls "$OUT/ready" | wc -l   # expect 20 (10 pages + 10 transcripts)
```

Record the tier assignment (`render_scan_sim.tier_histogram`, or the `degradation_tier` field
in `scan-manifest.json`) in the run notes: with ten documents the light/medium/heavy/severe
spread is statistical, not balanced, and the CER median must be read knowing which tiers it
covers. The PREREG bar is set against the RU **clean-set** median, so a draw heavy on `severe`
is a fact to state, not to hide.

## Verification status (2026-09-02, this lane)

| step | status |
|---|---|
| `augraphy` available to the corpus-prep interpreter | **VERIFIED** — 8.2.6; absent from agentkm's `.venv`, which is correct |
| `soffice --headless --convert-to pdf` on the zh sources | **VERIFIED** — 1-page PDFs |
| Han glyphs render (not tofu), tables survive | **VERIFIED** — `pdftotext` reads back the heading, the prose and the Markdown table rows |
| `pdftoppm` / `pdftotext` present | **VERIFIED** (`/usr/bin/pdftoppm`, `/usr/bin/pdftotext`) |
| the runline's flags exist on the tool | **VERIFIED** (`--source-dir/--output-dir/--transcripts-dir/--manifest/--page-png-dir/--emit-page-pngs/--page-cap/--seed/--no-netns/--all`) |
| **the ten degraded renders** | **VERIFIED, 2026-09-02** — the runline above ran end to end with the corpus-prep interpreter: 10 degraded page PNGs + 10 `pdftotext` transcripts, exit 0 |
| the transcripts read back as Chinese | **VERIFIED** — `transcripts/zh_probe_p01/1.txt` opens with the heading and prose verbatim |

**Tier draw at `--seed 20260902`** (statistical, not balanced — record it in the run notes and
read the CER median knowing it): **light 3 · medium 2 · heavy 3 · severe 2**; DPI 201–299 (re-rendered into `/tmp/zh-ocr` before sitting 1, session 65; `ready/` = 20 files).
Page 01 drew `severe`, so a single-page eyeball should not be mistaken for the set.

⚠ The degraded PNGs are large (~2.5 MB at 200 dpi). They stay in `/tmp` — only the sources
are committed.
