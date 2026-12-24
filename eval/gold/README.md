# eval/gold/ — versioned gold sets for `km-eval`

Gold data for the six eval suites (Design §9; addendum M7/M28; Wave 1 plan
`docs/plans/wave-1-eval-harness.md` "Fixed interfaces" is the normative contract). Everything
here is **synthetic** (`provenance: synthetic`): a fictional bilingual industrial
fluid-handling domain defined by `eval/corpus/worldspec.json`, realized as documents under
`eval/corpus/docs/`, with planted contradictions, homonym traps, cross-script twins, and scope
traps. Real-corpus gold replaces it in Wave 6b (same formats, `provenance: real`).

## Layout

```
eval/gold/
  ocr/            pages.jsonl + images/*.png            (OCRPage)
  extraction/     passages.jsonl, passages-authored.jsonl (ExtractionPassage)
                  double-annotation/                     (M28 10% sample — NOT loaded as items)
  resolution/     pairs.jsonl                            (ResolutionPair)
  contradiction/  pairs.jsonl                            (ContradictionPair)
  retrieval/      queries.jsonl                          (RetrievalQuery)
  task/           questions.jsonl                        (TaskQuestion)
  <suite>/manifest.json                                  (SuiteManifest, every suite)
```

Item models live in `src/km/evalx/goldset.py` and are the single source of truth for field
names and validation. The loader (`load_suite`) reads **every `*.jsonl` directly in the suite
dir** (non-recursive, sorted by filename) — subdirectories (`double-annotation/`, `images/`)
are never item sources.

## Formats (summary — `goldset.py` governs)

- **extraction** — one `ExtractionPassage` per line: passage text verbatim, corpus doc +
  `doc_char_start` anchor, and gold `entities` / `relations` / `claims`. Claims mirror the
  extractor prompt's OUTPUT block (M28: suite (b) mirrors the extractor JSON Schema); every
  claim span satisfies `quote == text[char_start:char_end]` exactly, and offsets are into the
  **passage**, not the doc.
- **resolution** — mention pairs (`a`/`b` sides with surface, language, context sentence, doc)
  labeled `same`/`different`, stratified by trap type × language pair.
- **contradiction** — self-contained claim-payload pairs with
  `expected ∈ {hard, requirement_gap, governance, scope_mismatch, bounds_anomaly,
  semantic_advisory, none}` plus `scope_compatible` / `bounds_exceeded` flags. Structured
  pairs must agree with `km.claims.modality_matrix.classify_pair` (validated on load).
- **retrieval** — queries with **span-based** relevance judgments
  `{doc, char_start, char_end, grade 0..3}` (D-IMPL-8 amended M28's original
  chunk-based format; Wave 3b maps a chunk as relevant iff it overlaps a judged span —
  OI-3). Judged docs must be text-format corpus files; grade ≥ 2 = relevant; every query has
  at least one relevant judgment.
- **task** — questions with a `gold_answer`, `expected_facts` (case-insensitive regexes that
  must match the gold answer — self-validating), `required_citation_docs`, and
  `required_tensions` (worldspec anomaly ids).
- **ocr** — rendered pages (`images/*.png`, produced by `eval/tools/render_ocr_pages.py`)
  with ground-truth markdown transcripts; tables carried both as GFM pipe-tables in the
  transcript and as `TableGold.cells` grids.

**Strata** are serialized for `strata_counts` by joining the stratum's values with `/` in the
plan-pinned field order (e.g. extraction `contract/ru`, resolution `homonym/en-ru`,
contradiction `hard/true`).

## `retrieval/` and `task/` here are NOT `gen_w2_eval_gold.py`'s output (OI-388)

`eval/tools/gen_w2_eval_gold.py` has a similar name but does **not** generate the `retrieval/`
(108 rows) and `task/` (32 rows) suites in this directory. Those two are the Wave-1 packs
committed 2026-07-06 (`5d7bab63`, task corrected in `51e23828`), judged against the Wave-1
corpus under `eval/corpus/`. The generator (session 33, 2026-08-17) emits the **W2** pair under
`eval/synthetic-run/gold/`: `retrieval/queries.jsonl` (`1.1.0-w2`, 340 rows) and
`task/questions.jsonl` (`1.0.0-w2`, 30 rows). It regenerates those two byte-identically.
None of these four files carries the D-IMPL-228 `synthetic, Fable-revalidated` label:
D-IMPL-228 revalidated extraction, contradiction and resolution only. **Never regenerate
`eval/gold/{retrieval,task}` with that generator.** It would replace them with a pack over a
different corpus. `test_the_committed_w2_gold_round_trips_byte_identically` pins these files by
round trip, not by regeneration. Evidence: `eval/reports/session-105/lane-x/30-oi388-probe.txt`.

## Versioning (M28)

Each suite's `manifest.json` pins `version` (`1.0.0-synthetic`), `provenance`,
`content_hash`, `item_count`, and `strata_counts`. `content_hash` is the sha256 of the
newline-joined `"<sha256(file bytes)>  <relative filename>"` lines (sorted by filename) over
exactly the files the loader reads — plus `images/*.png` for the ocr suite. Every scored
report (`eval/reports/<run_id>.json`) embeds the suite's manifest, so gate numbers are always
tied to a specific gold version. The extraction manifest's `annotation` block records the M28
double-annotation result (`double_annotated` / `agreement_claim_f1` / `adjudicated`); Task 16
owns it and `km-eval hash --write` preserves it.

**If you change any gold data file you MUST re-run** `km-eval hash --suite <X|all> --write` —
CI (`km-eval hash` without `--write`) fails on stale manifests, and `load_suite` refuses
mismatched hashes.

## Annotation flow (M28)

1. `km-eval template --suite <X>` prints a blank JSONL line (with a comment header) for the
   suite's item model — the annotation template.
2. Author/edit items in the suite's `*.jsonl` (new files directly in the suite dir are picked
   up automatically; Russian text must be real Cyrillic Russian).
3. `km-eval hash --suite <X> --write` to refresh the manifest, then
   `km-eval validate --suite <X>` until clean — validation enforces span grounding, doc
   anchors, matrix agreement, regex self-validation, volume floors, and worldspec/corpus
   cross-checks.
4. Extraction additionally carries a **10% blind double-annotation** sample under
   `extraction/double-annotation/` (`sample.jsonl` seeded selection, `annotator-b.jsonl`
   blind re-annotation, `adjudication.md` per-disagreement verdicts); agreement is computed
   with `score_extraction` (annotator B as prediction) and recorded in the manifest
   `annotation` block.

## Annotation conventions (pinned)

Pinned by the Wave-1 M28 adjudication
(`extraction/double-annotation/adjudication.md`, "Conventions pinned") — **read these before
annotating extraction gold**, including the Wave 6b real-corpus gold (same formats,
`provenance: real`). Deviating from them is what drove 24 of the 32 Wave-1 double-annotation
disagreements.

1. `entity_surface` = the **minimal distinguishing surface** as it appears in the text:
   bare designator/name without leading determiners (EN) and without inflected type nouns
   (RU). `Насос-3000`, not `насоса Насос-3000`; `GT-80 mechanical seal`, not
   `the GT-80 mechanical seal`.
2. Boolean negation: `value_raw` = the full predicate phrase as written,
   `value_norm` = `"false"` (a string, never a JSON boolean), `polarity` = `affirms`.
   `negates` is reserved for negated non-boolean assertions.
3. Quantity `value_raw` = hedge? + number + unit as written; bound words ("до", "up to")
   stay out when the attribute already names the bound (maximum/minimum).
4. `observation` for measured/reported properties of a specific instance (even in papers);
   `finding` only for study-level empirical results.
5. Scope keys and values, `value_norm` enum tokens, and unit tokens are canonical
   English/SI registry tokens, not surface strings.
6. Attribute names: canonical (`efficiency`), with hedges/qualifiers carried by
   `source_confidence`, not the attribute surface.

   *Erratum 2026-09-27 (OI-487 T.2, full text in `extraction/double-annotation/adjudication.md`):*
   "canonical" = the canonical property named in the passage's SOURCE language, never an English
   translation (the prompt's "attribute_surface … VERBATIM in the source language"); and convention 3
   keeps a bound phrase IN `value_raw` when the attribute does not name the bound (applied uniformly to the
   eight census rows); the qualifier "contiguous with the value" is a NEW reading of item 3 introduced by that
   erratum for a bound the attribute noun separates from the value (siblings and exclusions listed there). Gold corrections
   ride committed patches: `eval/corpus/worldspec.revalidation-patch.jsonl` (generated rows) and
   `extraction/patches/` + `eval/tools/gold_patch.py` (authored rows) — never a hand edit.

The extraction scorer's pinned `norm()` strips ONE leading English determiner from surfaces
at match time (D-IMPL-10), so a determiner slip on the EN side is metric-forgiven — but the
gold files themselves follow convention 1 everywhere, and the RU type-noun rule has no
metric-level forgiveness. The extractor-prompt side of convention 1 is pinned by OI-5
(Wave 2).

## How to re-run

```bash
source .venv/bin/activate
python eval/tools/build_manifest.py         # rebuild eval/corpus/manifest.json from fragments
km-eval hash --suite all                    # manifests up to date? (--write to refresh)
km-eval validate --suite all                # loader rules + cross-checks + volume floors
km-eval run --suite all --adapter stub-perfect   # full harness; report in eval/reports/
```

`stub-perfect` returns the gold answer for every item — every quality metric must come out
1.0 and every error metric 0.0; anything else is a scorer or gold bug. Real adapters arrive
with the Wave 2 bake-offs (`--write-gates` is refused for stub adapters — `StubGateError` —
so stub numbers can never reach `km.strata_gates`).

To regenerate the generated corpus + derived extraction gold from the worldspec:
`python eval/tools/generate_corpus.py --seed 42` (the shipped corpus's seed, recorded in
`eval/corpus/manifest-generated.json`; deterministic — same seed, byte-identical output,
**including** gold corrections adjudicated in `double-annotation/adjudication.md`, which are
ported back into the generator's derivations; writes `manifest-generated.json` + generated
docs + `extraction/passages.jsonl`), then rebuild the merged manifest and re-hash/validate as
above. Regeneration preserves the extraction manifest's non-derived fields (`annotation`,
`version`, `created`) and recomputes only `content_hash` / `item_count` / `strata_counts`,
exactly like `km-eval hash --write`. OCR pages:
`python eval/tools/render_ocr_pages.py` (then `km-eval hash --suite ocr --write`).
