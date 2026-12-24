# E9 B2 zh-scope probe pack — INPUT manifest

**Pack:** `eval/packs/model-validator/zh-scope/`
**Built:** 2026-09-02, offline, zero endpoint calls, zero database reads, zero production writes.
**Governing plan:** `docs/plans/evolution-2/e9-zh-first-class-plan.md` §B2.
**Pattern:** `docs/plans/evolution-2/model-probe-and-validator-design.md`; layout follows the
committed `eval/packs/model-validator/oi144-scope/` pack.
**Readout rules:** `PREREG.md` in this directory — written before any number existed.
**Runner:** `eval/tools/zh_probe_pack.py`.
**Trust label:** `zh probe pack (authored), single-sitting reading`.

> ⚠ **This pack is AUTHORED, not gold.** Every zh, en and ru string in it was written for
> this pack; nothing was drawn from the corpus, from `eval/gold/`, or from a model. It is
> evidence about the SERVED MODELS and never about the corpus, and no number it produces
> lights a `km.strata_gates` row. Where a probe needs a quality denominator that only real
> zh silver could supply (extraction recall/precision), the pack deliberately does not
> pre-register one — see PREREG §4.

## Files

| path | rows | what |
|---|---:|---|
| `PREREG.md` | — | the pre-registered measurements, baselines and readout rules |
| `p-embed/pairs.jsonl` | 120 | zh/en parallel technical sentences; 30 also carry `ru` |
| `p-embed/recall.jsonl` | 60 | zh queries labelled to one gold pair |
| `p-visual/pages.jsonl` | 10 | page index: three source files + the three pair ids per page |
| `p-visual/sources/page-NN-{zh,en,ru}.html` | 30 | the same three sentences per page in three languages |
| `p-visual/RENDER.md` | — | the local render runline (HTML → PDF → 200 dpi PNG) |
| `p-extract/passages.jsonl` | 20 | zh technical passages, 303–420 chars, + `expected_facts` |
| `p-ocr/pages.jsonl` | 10 | OCR page index |
| `p-ocr/sources/zh_probe_pNN.txt` | 10 | zh page sources for `render_scan_sim.py` |
| `p-ocr/RENDER.md` | — | the scan-sim runline (new seed, `--page-cap 1`) + its toolchain status |
| `p-rerank/queries.jsonl` | 30 | zh queries (+ EN gloss) over 10 three-language candidates |
| `p-generate/queries.jsonl` | 30 | zh queries (+ EN gloss) with three context pairs each |

## Item schemas

**`p-embed/pairs.jsonl`** — `pair_id` (`zh-001`…`zh-120`, stable), `domain`
(`crypto` · `network` · `energy` · `aiinference` · `medical` · `mechanical` · `software` ·
`documents` · `general`), `zh`, `en`, optional `ru`, `zh_chars`, `en_chars`.

**`p-embed/recall.jsonl`** — `query_id` (`q-NNN`, the gold pair's number), `query_zh`,
`gold_pair_id`, `domain`.

**`p-extract/passages.jsonl`** — `passage_id` (`px-NNN`), `language` (`zh`),
`source_type_hint` (the document shape the passage imitates: `standard` · `techdoc` ·
`paper` · `news` · `guidance` — a LABEL, not a manifest row), `section`, `text`, `chars`,
`expected_facts`.

**`p-rerank/queries.jsonl`** — `query_id`, `query_zh`, `query_en`, `gold_pair_id`,
`candidate_pair_ids` (10, **gold first** — the runner reads index 0 as the relevant one),
`domain`.

**`p-generate/queries.jsonl`** — `query_id`, `query_zh`, `query_en`, `answer_language`
(`zh`), `gold_pair_id`, `context_pair_ids` (3, gold first), `domain`.

## Construction

* **The 120 pairs** were authored domain by domain to mirror the shapes the corpus actually
  contains — crypto/standards parameter tables, RFC datagram fields, LNG capacities, inference
  benchmarks, dosing schedules, pump/materials specifications, this system's own operational
  facts, and a low-numeric prose tail. Roughly two thirds carry a number, a unit or a standard
  designator, because that is where a cross-lingual embedding is most likely to be wrong in a
  way that matters.
* **Scripts are checked, not assumed.** Every `zh` side is HAN-dominant, every `en` side
  LATIN-dominant and every `ru` side CYRILLIC-dominant under
  `km.common.lang.dominant_script` — pinned by
  `tests/unit/eval_tools/test_zh_probe_pack.py`. Two sentences were rewritten during
  construction because long Latin identifiers (`X.509`, `HNSW`, `ef_construction`) made the
  zh side Latin-dominant by unit share.
* **The 30-pair Russian subset** is a fixed stride over the 120 (pair numbers 1, 5, 9, …, 117),
  so it spans all nine domains rather than clustering in the first block. It is what gives
  P-EMBED its same-day ru↔en comparator, P-VISUAL its third language, and P-RERANK its ru cell.
* **The 60 recall queries** are the odd-numbered pairs, written as questions or paraphrases —
  never as a substring of either side of their gold document (a test pins this; without it the
  probe would measure string matching).
* **The 20 extract passages** were authored at 303–420 characters. The plan's 300–900 band is
  a character band, and dense zh carries roughly twice the content per character of English,
  so passages at the bottom of the band already hold 8–20 extractable facts each. Three carry
  Markdown tables (AES parameters, the SHA-2 family, an inference benchmark) because table
  chunks are where the scope-key defect family lives (OI-144 manifest, surprise 1).
* **`expected_facts`** is a reader's aid, listed in English so a non-zh-literate reviewer can
  scan the output. It is explicitly NOT gold: PREREG §4 pre-registers no recall or precision
  number against it.
* **The 10 visual pages** are three consecutive pairs of the Russian subset each, so the three
  language renders carry identical content and identical layout — the only difference between
  them is the script.
* **The 10 OCR pages** are the first ten extract passages with their section headings. They are
  reused deliberately: the OCR transcript comes from `pdftotext` on the same PDF the raster
  came from, so it is exact by construction regardless of the source's provenance, and reusing
  authored text keeps the pack one artefact rather than two.

## Deviations and stated limitations

* **D1 — the extract passages sit at the bottom of the plan's char band** (303–420, not
  300–900). Deliberate, per the density argument above; a 900-character zh passage would carry
  ~40 facts and turn one batch into an outlier.
* **D2 — no zh silver, therefore no extraction recall/precision.** PREREG §4 registers
  well-formedness and span fidelity only, and records that VI-4 stays partly `[A-TRAIN]`.
* **D3 — the OCR baseline is historical**, not same-day (PREREG §5 says why: like-for-like
  substrate, and no RU silver capacity in this sitting).
* **D4 — P-GENERATE composes over the pack's own cite blocks**, not through
  `km.retrieval.composer`. It exercises the real deterministic `citation_check`, not the
  composer.
* **D5 — the renders are not in the repo.** Page images are binary, per-run and reproducible
  from the committed sources by the two RENDER.md runlines; only the sources are frozen.

## Reproduction

The JSONL files are the frozen artefact. They were emitted by a scratchpad build script from
authored Python literals; the script was deliberately kept out of the repo (design §2.7 — the
pack itself is the artefact). The renders reproduce from the committed sources via the two
`RENDER.md` runlines; `render_scan_sim.py` is seeded and per-document deterministic, so the
OCR pages rebuild identically given the same seed and the same augraphy version.
