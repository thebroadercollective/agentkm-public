# fa-scope-ing — INPUT manifest (FA-B2 ingestion-set probes for Farsi, OI-868)

**Pack:** `eval/packs/model-validator/fa-scope-ing/`. **Built:** 2026-11-17, session 142 lane s142-ing2-inst (builder B11),
offline: zero endpoint calls, zero database reads or writes. **Readout rules:** `PREREG.md`. **Runner:**
`eval/tools/fa_ing_probe_pack.py`. **Renders:** `RENDER.md`. **Trust label:** `fa ingestion probe pack (authored),
single-sitting reading`.

> This pack is AUTHORED, not gold and not corpus text. Every Persian and English string in `passages.jsonl` and
> `figures.jsonl` was written for this pack (Opus 5.5, session 142, lane s142-ing2-inst) as synthetic technical text in
> the shapes the corpus carries (parameter statements, designators, units, dates in the Solar Hijri calendar); none was
> drawn from the corpus, from `eval/gold/`, or from a model's output. The retrieval-half inputs it reuses are frozen
> and read only: `eval/packs/model-validator/fa-scope/fa_text.json` (Persian renderings of the zh-scope English) and the
> zh-scope English/Russian sentences and visual pages.

## Files

| path | rows | what |
|---|---:|---|
| `PREREG.md` | — | the pre-registered measurements, bars and the TEST CARD |
| `RENDER.md` | — | the sitting's render runlines (visual pages, scan-simulated OCR pages, figure cards) |
| `passages.jsonl` | 16 | Persian technical passages with English twins; the first 10 are also the OCR pages |
| `figures.jsonl` | 12 | figure cards: a title and four `label: value` rows, Persian and English twins |

Reused by path (never copied): `fa-scope/fa_text.json` (60 pairs, 30 rerank questions used here as recall queries),
`zh-scope/p-embed/pairs.jsonl` (English and Russian sides), `zh-scope/p-rerank/queries.jsonl` (gold ids, English glosses),
`zh-scope/p-visual/pages.jsonl` and `zh-scope/p-visual/sources/page-NN-{en,ru}.html`.

## Item schemas

**`passages.jsonl`** — `passage_id` (`fx-001`…`fx-016`), `source_type_hint` (`standard` · `techdoc` · `paper` · `news` ·
`guidance`; a LABEL, not a manifest row), `section_fa`, `section_en`, `text_fa` (226–343 characters), `text_en`.
**`figures.jsonl`** — `figure_id` (`ff-01`…`ff-12`), `title_fa`, `title_en`, `lines_fa` (4), `lines_en` (4).

## Generated sources (not committed; `write-sources`)

54 HTML files, deterministic (self-test line `FA-ING C2 SOURCES` pins their joint sha256): `visual-fa/pv-NN-fa.html` (10),
`ocr-fa/fa_ing_pNN.html` and `ocr-en/fa_ing_pNN.html` (10 + 10, same basenames), `fig-fa/ff-NN.html` and
`fig-en/ff-NN.html` (12 + 12). Persian pages carry `dir="rtl"` and the Noto Naskh Arabic face (fonts-noto-core,
R-142-23); Latin pages a serif face.

## Construction checks (executed; `eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out`)

Zero Arabic yeh (U+064A) or kaf (U+0643) in every Persian string; ZWNJ present where Persian writes it; every recall gold
among the 60 pool pairs and no query a substring of its gold; every passage and figure with its twin; four rows per card;
the scan seed of record draws light 7 / medium 3 for the ten OCR basenames.
