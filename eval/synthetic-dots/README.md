# `eval/synthetic-dots/` — a targeted dots diagnostic (OI-433)

Six born-digital synthetic documents (3 EN, 3 RU, 10 pages) carrying the formatting the
incumbent `km-ocr` (Qwen3-VL alone) is on record as losing, and which the dots→Qwen hybrid
should be able to reach. Built by `generate.py`, rendered by `scripts/oi433/build_synthetic_dots.sh`.

**REPORT-ONLY, and that is structural.** A diagnostic is not a gate (D-IMPL-278 decision 1):
no bar, no threshold, no verdict rule, no pass/fail vocabulary, and no `km.strata_gates` row
is ever written from it. Trust label `synthetic`; **never pooled** with the OI-11 bake-off
packs (P1–P4); not a pre-registration; licenses no `[ocr].hybrid_enabled` flip — that
decision lives in `eval/packs/ocr-bakeoff/PREREG-oi11.md`.

**Truth by construction.** Every gold file is written from the same `DATA` the PDF is drawn
from — never parsed back out of the PDF: the GFM writer, the layout model and the arms are
the things under test (the rule `scripts/oi11/p4b_seed.py` states for P4b).

## Weakness → document → page

| class | cited weakness | doc (EN / RU) | page |
|---|---|---|---|
| `merged_table` | T4 C2 0/24 recall, PREREG §5.8: `rows_to_gfm` collapses colspan/rowspan | `d1-duty-matrix-en` / `d4-matritsa-ru` | 1 |
| `dense_list` | OI-258, PREREG §5.9 (ii): ~8 interleaved entries dropped at `ocr_conf` 0.995 | `d2-references-en` / `d5-spisok-ru` | 1, 2 |
| `figure_beside_text` | D-IMPL-18 / PREREG §2a, §6: a `Picture` element re-routes the whole page | `d3-figure-columns-en` / `d6-shema-ru` | 1 |
| `two_column` | OI-256 / PREREG §5.5: multi-column with running furniture | `d3-figure-columns-en` / `d6-shema-ru` | 2 |
| `formula` | `DOTS_LAYOUT_PROMPT` category `Formula` (LaTeX); the incumbent prompt asks for none | `d3-figure-columns-en` / `d6-shema-ru` | 2 |
| `furniture` | `Page-header` / `Page-footer` categories; PREREG §5.5's furniture filter | all six | every |

Each table carries **both** span kinds: a `colspan=2` header (`Duty point` / `Standby point`)
whose loss makes every flow and head number ambiguous, and a `rowspan=2` stub. Each dense-list
page carries **12 numbered entries** mixing Latin and Cyrillic authors — above §5.9 (ii)'s
`>= 12` list-like lines by declared construction (the FRACTION is a property of the emitted
transcript: measured next session, not declared here).

## Substrates

Two per page, so both arms can be run over both:

- `pages-born-digital/<doc>/<n>.png` — clean rasters of `corpus/*.pdf` at **200 dpi** through
  `km.common.mupdf.page_pixmap`.
- `render/pages/<doc>/<n>.png` — `render_scan_sim.py` degraded pages (corpus-prep venv;
  augraphy is never in agentkm's `.venv`). Seed rule, per document: the smallest integer
  `>= 20260919` with `assign_tier(<stem>, seed) == "light"` (the stem is the key the renderer
  uses). The tier the renderer **applied** is read back from `render/scan-manifest.json` into
  `manifest.json` as `tier_applied` (all six `light`; seeds 20260919–20260927, dpi 224–284).

`render/<doc>.pdf` and `render/transcripts/` are renderer **by-products, kept for
reproducibility only** — never a reference (the substrate is the page PNGs; the gold is the
declared structure under `gold/`). `manifest.json` carries every file's sha256, page count,
language, weakness classes, render seed/tier/dpi and the generator's own sha, and
`weakness_not_targeted` names what this pack deliberately does NOT carry (near-blank
abstention, chart-axis ladders). `generate.py check` rebuilds and compares.

## Next session — the evaluation procedure (report-only)

1. Serve the ingestion set and run the D2 dots serve probe FIRST, committing its reading:
   `bash eval/reports/session-97/w8-4/step2b/d2-dots-serve-probe.sh` — a non-SANE reading
   voids the leg (PREREG §4 serve precondition; a "Reply OK" 200 certifies nothing).
2. The page sets are **already written**: `pilot-set-born-digital.jsonl` and
   `pilot-set-scan-sim.jsonl` (10 rows each, the pilot's row schema incl. `substrate`,
   `layout_class`, `tier`, `language`, `in_scored_sample: false` — `transcribe_one` copies
   those onto every emitted row via `.get`), plus `pilot-manifest.json` with each set's `n`,
   composition and sha256 in the shape the bake-off's set entries use.
   **Do NOT register this pack in `eval/packs/ocr-bakeoff/pilot/manifest.json`:** it is the
   PINNED OI-11 artefact the step-3 plan §2.0 moves once and re-protects, and a
   `synthetic`-trust pack is never pooled into the bake-off sets. Land instead a
   `--manifest <path>` override on `eval/tools/ocr_bakeoff/pilot.py` (default
   `PILOT_MANIFEST`, so the bake-off path is byte-identical; `pilot.py` is not among the
   pin's `scorer_commits`), pointed at this pack's manifest, outside any draining leg —
   `preflight`'s set-name (= jsonl stem) and sha rules then bind here. Rows carry absolute
   `image_path`s: regenerate with `generate.py pilot-sets --image-root <checkout>` if the
   pack does not sit at `/home/user/source/agentkm`.
3. Both arms, at the dispatcher's per-engine width (`KM_DISPATCH_URL` must be set):
   `python -m ocr_bakeoff.pilot --arm incumbent --pages eval/synthetic-dots/pilot-set-scan-sim.jsonl --out <run>/incumbent --width 8 --attest`
   then the same with `--arm hybrid`, and again for `pilot-set-born-digital.jsonl`. No
   `--allow-scored` is needed: no row is scored.
4. Read, per page, as a small table — incumbent markdown vs hybrid markdown vs the declared
   gold: merged-cell semantics recovered; list entries recovered (by entry number, in order);
   `picture_flagged` and the `Picture` box vs the declared `figure.bbox_pt`; the three facts
   beside the figure present; column order; formula present; furniture separated from body.
   Counts and examples only — no threshold, no verdict, no gate row.

⚠ **Read spans off the dots JSON, not the markdown.** `html_table_to_gfm`
(`src/km/evalx/ocr_normalize.py:46-71`) repeats a `colspan` cell's text and ignores `rowspan`,
and `dots_json_to_markdown` converts before anything downstream sees the HTML — so the span
evidence lives only in the checkpointed `raw.jsonl` field `dots_layout_json`
(`pilot.py:transcribe_one`). Scoring the converted markdown for merges would measure the
writer, not the model.
