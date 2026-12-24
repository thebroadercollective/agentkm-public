# FA-B2 ingestion-set probes for Farsi: P-EMBED-FA, P-VISUAL-FA, P-EXTRACT-FA, P-OCR-FA, P-FIGURE-FA (OI-868, ING-2 leg L8)

Pre-registered before any endpoint call of these probes (session 142, lane s142-ing2-inst, builder B11, 2026-11-17).
Nothing below moves after a number exists; a bar that turns out wrong is reported as wrong against the reading it
produced and its defect is filed, never edited. The frozen state is the lane commit that first carries this file; each
run header records the pack's input sha256s (`pack_sha256`), and the self-test prints them
(`eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out`, lines `FA-ING C2 INPUT`).

**What it is.** The ingestion half of OI-868 ("each alias has a verdict under the PREREG"): does the served INGESTION set
handle Persian? Five probes over six aliases: `km-embed-text-ingestion` (P-EMBED-FA), `km-embed-visual-ingestion`
(P-VISUAL-FA), `km-extract-1` and `km-extract-2` (P-EXTRACT-FA), `km-ocr` and `km-ocr-dots` (P-OCR-FA), and `km-ocr` again
through the figure stage's call (P-FIGURE-FA). The retrieval half (P-RERANK-FA, P-GENERATE-FA) is read
(`eval/packs/model-validator/fa-scope/PREREG.md`; `eval/reports/session-142/lanes/c-ret/reading-fa-b2/`). Template: the
zh-scope pack (`eval/packs/model-validator/zh-scope/PREREG.md` sections 0, 1, 2, 4, 5, 8) and the frozen fa-scope kit,
re-built where the zh sitting showed an instrument fault (sections 2 and 3 say which). Evidence about the SERVED MODELS,
never about the corpus; it lights no gate row and moves no lever (EVAL.10).

**Pack.** AUTHORED, not corpus, not gold, not model output (`manifest.md`): the fa-scope Persian renderings of the zh-scope
English (60 sentences, 30 queries; `fa-scope/fa_text.json`, frozen, read only), the zh-scope English/Russian visual pages
(by path), and this directory's `passages.jsonl` (16 Persian technical passages with English twins, Opus-authored for this
pack) and `figures.jsonl` (12 labelled figure cards, Persian and English twins). Standard Persian letters (U+06CC, U+06A9),
the half-space U+200C where Persian writes it, Persian digits; Latin designators keep ASCII digits. Runner:
`eval/tools/fa_ing_probe_pack.py`. Renders: `RENDER.md` (made at the sitting, once, and used by both runs).

## 0. Standing rules that bind every probe

| Rule | How it is enforced |
|---|---|
| Gateway stable names only (PLANE.05) | every call goes through `km.common.llm.LLMClient`; the runner names no host or port. `km-ocr-dots` (outside MODEL_NAMES) is reached exactly as production reaches it, `ocr_page(model=[ocr].hybrid_dots_model)`; the runner refuses if that key does not name `km-ocr-dots` |
| Dispatcher admission (PLANE.06) | `LLMClient` self-admits at `/acquire`; a live leg REFUSES without `KM_DISPATCH_URL` (tested) |
| `--adapter live` (EVAL.25) | a live leg refuses without it; `scored.json` carries `"adapter": "live"` |
| Cache bust on every measurement (EVAL.18) | `/embeddings`: `cache:{no-cache}` re-asserted in `extra_body`; `/vllm/embeddings`: the client's OI-607 key, and P-VISUAL-FA re-embeds one image and records `cache_check` (zh m-2); `/chat/completions` extract: production's `_extract_extra_body` carries the bust; `ocr_page`: hard-coded by the client |
| Thinking stated (PLANE.16) | the extract call sends `thinking_kwargs(False)` in the call; a production body that already states the flag must state False or the runner refuses. **Deviation, recorded:** `LLMClient.ocr_page` takes no extra body, so the OCR and figure calls cannot state the flag without a change under `src/` that would alter the request this probe exists to measure; they keep production's body. Both aliases serve Instruct roots (`docs/model-mapping.md`: `Qwen/Qwen3-VL-8B-Instruct`, `dots-studio/dots.mocr`); the identity read records the root at each leg. The existing thinking-pin row classifies the method: `tests/unit/test_thinking_default_pin.py` EXPECTED `("src", "common/llm.py", "ocr_page"): ("other-alias", 1)` (km-ocr is never a generation alias and never receives `chat_template_kwargs`). **D7 (D-164): a think block (`<think>` or `</think>`) in any OCR or figure answer VOIDS the run** (`void_reason` in `scored.json`) |
| PLANE.15 precondition (review m3) | before the first leg on each newly served engine a checkable-answer probe runs and its reading is committed: the extract engines by the sitting's serve acceptance (L1, `scripts/s142/ing1_serve_acceptance.py`; the ING-1 reading of record is `eval/reports/session-142/ing1/run-1/accept-rh/VERDICT.txt`); every alias of this pack by the leg's own `--run rehearsal --limit 1`, whose `scored.json` carries `checkable_answer` (an OCR / figure unit within CER 0.15, an extract batch schema-valid with every claim grounded, an embed unit with non-zero vectors). A leg whose `checkable_answer.ok` is false is not run |
| Fan-out at the per-engine cap (PLANE.13, OI-390) | units run through `km.common.bounded_run` at `resolve_fanout_width` over the aliases a leg touches (extract: the SUM of the caps over `[extraction].endpoints`, `passrecall.drive.resolve_extract_width`, review r1 n1) (embeds: cap 1, one request of up to `embed_batch` inputs in flight, PLANE.11); `max_in_flight_at_submit` is in `scored.json` |
| Engine identity (PLANE.07, PLANE.24) | `km.common.serving.engine_serve_identity` for every alias a leg touches, at the start and the end, full field set printed and stored; an unreadable identity STOPS; a compared field that moves makes the run VOID |
| Checkpointing | `raw.jsonl` under `<out>/local-only/`, one flushed row per unit as it completes; a raising unit becomes an error row; `--resume` re-runs only missing or errored units; a run that did not record every unit reads INCOMPLETE; a `--limit` rehearsal always reads INCOMPLETE |
| Call ceiling (review r1 m11) | each run counts its model calls (an embed call counts its requests) and REFUSES the first call past the per-run ceiling the cost computation gives (`leg_plan`, section 7); a refused unit is an error row, so the run reads INCOMPLETE; the count is `call_budget` in `scored.json` |
| No silent overwrite (review r1 m10) | a live leg refuses an `--out` that already holds `local-only/raw.jsonl` unless `--resume` is given |
| Client purpose (review r1 n3) | `LLMClient(purpose="eval")`, so every gateway-ledger row is stamped as an eval call |
| Twin run | each probe runs twice, A then B, same sitting, same renders, cache busted; `twin` gives the reading |

**The extract prompt.** P-EXTRACT-FA uses the DEPLOYED extractor prompt (`render_extractor_call(..., system_prompt=None)`),
rendered with the run's own km.toml, and stamps it (`prompt_version_lockstep`: rendered sha256, pinned sha256, version,
chunk-language list) in the header. **D3 (D-164): the reading of record is on the ING-2 candidate tree**, whose rendered
extractor prompt is `3ca6a498e90fdab584f8214fa201594adb85296d08702f291604aab2e5137da5` (H-VERSION, D-117), or — if D2
comes out by the D2 kit or a TC-FA-4 card (D-187) — `3eed703b2ed0847697891981785204886ec11481fdcdf6688e2a0e0b60e7e5c5`
(v1.3-fa.md); runs A and B accept either registered render, record which (`request_shape.reading_tree_prompt` in the header) and
REFUSE any other rendered bytes; a rehearsal may run on another tree and records its sha. Why the deployed-on-candidate
prompt: OI-868 asks whether the served model handles Persian under the request production will send after ING-2; a
candidate ARM prompt (TC-FA-4's) is TC-FA-4's question.

## 1. P-EMBED-FA (`km-embed-text-ingestion`)

**Inputs.** The 60 fa/en pairs of `fa_text.json` (the 30 that carry Russian included), and as recall queries the 30
fa-scope rerank questions (`query_fa`, each labelled to one gold pair among the 60) with their English glosses.
**Measurement.** As zh section 1, on 60 pairs: `pair_cosine_mean` (fa<->en), the stride non-partner mean (10 per item, the
zh walk), `separation`, `ru_en_cosine_mean_30` vs `fa_en_cosine_mean_30` on the same 30 pairs, and recall by conservative
rank (ties against the gold) in three arms over 60-document pools: fa query -> fa pool, fa query -> en pool, and the
**same-day EN control** en query -> en pool (zh section 1 had no English queries; this pack has them).

**SERVED-ADEQUATELY** iff all seven hold: `pair_cosine_mean >= 0.60`, `separation >= 0.15`, `fa_fa R@1 >= 0.60`,
`fa_fa R@5 >= 0.80`, `fa_en R@5 >= 0.70` (five sanity floors, uncalibrated, the zh pack's values), and the two calibrated
clauses `ru_en - fa_en cosine deficit <= 0.05` and `en_en R@5 - fa_fa R@5 <= 0.10`. Else **NOT-ADEQUATE**; a missing
vector unit: **INCOMPLETE**.

REV.10. (a) Moved by how close the served model places a Persian sentence to its translation and to its question.
(b) Also moved by pack composition (60 documents; the rerank questions were written for a 10-candidate list, so a
same-domain neighbour can outrank the gold in EVERY arm, which the EN control absorbs), the stride negatives (harder than
random, conservative), and serving (the identity read). (c) No fa emission exists before the sitting; the nearest real
emission, the zh sitting on the same 30-pair structure, passed every zh floor (`eval/reports/session-65/e9-b2/p-embed/`),
so the floors are reachable by this model family; they are not computed for fa. (d) Synthesized vectors: aligned PASS,
unrelated and one-pair-shifted FAIL (C3).

## 2. P-VISUAL-FA (`km-embed-visual-ingestion`, dimension 1024 pinned)

**Inputs.** The 10 zh-scope visual pages: the fa page is generated from the same three pairs (`write-sources`,
`dir="rtl"`, Noto Naskh Arabic), the en and ru pages are the zh-scope HTML files by path; all rendered at 200 dpi.
**Re-built against the zh rule (REV.10 (b)).** The zh clause `mean cos(zh,en) >= mean cos(ru,en) - 0.05` read NOT-ADEQUATE
(0.619/0.607 vs 0.7075, OI-277) and is confounded: a Cyrillic page and a Latin page share letter shapes, so the ru<->en
control is advantaged by appearance, not content; a Persian page does not share them. That clause is kept REPORT-ONLY here
(`report_only` in `scored.json`). The verdict reads **page identification**: for each fa page, is its own en twin the
nearest of the 10 en pages (conservative rank)? The same-day control is the same question for the ru page.

**SERVED-ADEQUATELY** iff 10 of 10 pages are complete in all three languages, `fa_en_top1 >= 9` of 10 (sanity floor,
uncalibrated) and `fa_en_top1 >= ru_en_top1 - 1` (calibrated, same-day). Else **NOT-ADEQUATE** / **INCOMPLETE**. Reported:
the mean margin (own twin minus the best other) per arm, the three mean cosines, and (review m1) top-1 SEPARATELY on the
3 pages that test Persian reading — the pages whose fa text carries no ASCII letter or digit, so no shared Latin
designator can identify them: pv-05, pv-09, pv-10 (`persian_reading_pages`; self-test line `FA-ING M1`), with the ru
control on the same 3. The runner refuses if
`embed_visual_images` would call another alias or the alias answers at a dimension other than 1024.

REV.10. (a) Moved by whether the image embedding carries page CONTENT across scripts. (b) Also moved by layout (the
template is shared by all three languages), font, render resolution, and the 10 pages' domain spread (stride triples:
neighbouring pages differ in content, which makes identification easy). (c) Known limit stated before the run: the
ceiling is likely 10 of 10, as the rerank probes saturated; a PASS says the arm is not blind to Persian pages, not that it
ranks them as well as Latin ones. (d) Synthesized vectors: twins nearest PASS, every fa page the same vector FAIL, a
missing page INCOMPLETE (C3).

## 3. P-EXTRACT-FA (`km-extract-1`, `km-extract-2`)

**Call.** Production's shape, as zh section 4: `render_extractor_call` (deployed prompt, cold registry,
`reference_plane=False`, the zh m-5 deviation), batch 4, the request body from production's `_extract_extra_body`
(constrained `response_format`, `repetition_detection`, cache bust) plus `enable_thinking` False, `max_tokens` =
`[extraction].max_output_tokens` (the symmetric cap, ING.23), `temperature` and the client read timeout from
`[extraction]`, `max_retry_tokens` capped as production caps it. Refuses when `guided_json_enabled` is false. The model sent
is `[extraction].endpoint`. A client outside a worker carries no stage, so km-dispatch gives its waiter the whole extract
capability (lane `bench`, empty engine set) and places least-loaded first; the model name cannot pin an engine. Each row
records the granted engine (`last_endpoint`, from `x-km-endpoint`). With 8 units in flight at once both engines normally
serve, but it is a property of the dispatcher's state, not guaranteed: an alias that served no batch reads
`INCOMPLETE (not exercised)` (no reading for it), and the `--limit` rehearsal records which engines granted.
**Inputs.** 16 passages in Persian and, in separate batches, their 16 English twins: 4 fa + 4 en batches per run.
**Re-built against the zh rule (REV.10, EVAL.12, EVAL.17).** zh section 4 gated on `text[char_start:char_end] == quote`
and read 2 of 327 with every quote an exact substring (OI-278): model offsets are an instrument fault, because production
never trusts them (it re-locates every quote). Here a claim is **GROUNDED** when its offsets slice the quote exactly OR
production's own ladder `km.claims.extract._locate_quote` (with the Persian fold tier where `_fa_tier_applies`) places it
uniquely; the offset match alone is report-only.

**SERVED-ADEQUATELY** iff the run is complete (8 of 8 batches), the EN control is valid (4 of 4 en batches schema-valid
with at least one claim; else **CONTROL-INVALID**, a no-reading verdict), and all hold: 4 of 4 fa batches schema-valid
(by construction: constrained decoding), `fa claims >= 0.5 x en claims` and > 0 (yield floor, uncalibrated: a model that
emits nothing would ground trivially), `fa grounded rate >= 0.90` (sanity floor, uncalibrated) and
`en grounded rate - fa grounded rate <= 0.03` (calibrated, same-day). Else **NOT-ADEQUATE**. The verdict is pooled over the
two engines (one root); `per_alias` gives each alias the pooled verdict when it served at least one batch and both
identities read the same root, else `INCOMPLETE (not exercised)`; per-engine numbers are report-only.

REV.10. (a) Moved by whether the served model quotes Persian source text verbatim enough for production to anchor it, and
emits schema-valid Persian claims at an EN-comparable volume. (b) Also moved by the prompt (stamped), the locate ladder
(production's, imported, so a ladder change moves both arms alike), the twins' content (the English is a translation, not a
copy: claim counts differ naturally, hence a 0.5 yield ratio and not parity), and placement (pooled). (c) Nearest real
emission: zh sitting 1, 327 claims, every quote an exact substring (grounded 327/327 by this ladder's first rung,
OI-278's record), so the 0.90 floor is reachable; not computed for fa. (d) Synthesized envelopes through the real
validator and ladder: substring quotes PASS; paraphrased fa quotes, one truncated fa batch, and no fa claims FAIL (C3).
Limit: well-formedness and anchoring only; claim CORRECTNESS needs Farsi silver (FA-GOLD), not this probe.

## 4. P-OCR-FA (`km-ocr` and `km-ocr-dots`, one verdict each)

**Route, and why two sub-legs.** With `[ocr].hybrid_enabled = "auto"` and the certified dots engine present, production
sends every scanned page to `km-ocr-dots` first (`DOTS_LAYOUT_PROMPT`, then `dots_json_to_markdown`); `km-ocr` reads the
Picture-flagged, fallback and dots-absent pages. Each alias therefore reads every page alone (`ocr_page`, production
prompt and parameters: `[ocr].prompt_path`, `max_tokens`, `temperature`, `repetition_detection`, read timeout; no
escalation, zh m-6); the dots answer goes through production's own fence strip, `json.loads(strict=False)` and
`dots_json_to_markdown`, and an unreadable layout scores the page as fully missed. This is not production's route MIX;
the per-page Picture flag and layout result are reported. Both outputs pass `normalize_ocr_markdown` (the caller's step).
**Inputs.** The first 10 passages as pages (heading + passage), Persian (`dir="rtl"`, Noto Naskh Arabic) and English twins,
degraded by `eval/tools/render_scan_sim.py` (corpus-prep interpreter) with the **seed of record 20268598**: the first seed
from 20261117 whose ten basenames draw only the light and medium tiers with 2 to 3 medium (the owner's planned 80/20
light/moderate scan share, FA-23 section 1); computed by the renderer's own pure `assign_tier` (self-test line
`FA-ING C2 SCAN SEED`: light 7, medium 3). The two languages render in separate invocations under the SAME basenames, so a
page and its twin share tier and dpi.
**Reference — not FA-23, not pdftotext.** Each page is scored against its AUTHORED text, which is exact. The FA-23 scan
gold is not used for a verdict: its own note says no transcript is exact (the lam-alef pair transposed in every
transcript, bidi controls, detached letters; `docs/plans/session-142/farsi/FA-23-SCAN-GOLD.md` sections 0 and 4), it is
corpus text, and its only copy is a local-only folder; the transposition comes from the renderer's `pdftotext` transcript,
which this probe never reads.
**Scoring fold (C1).** Both sides pass production's FTS split fold (`fa_fold.fold_view(..., DELTA_FTS_SPLIT)`: bidi controls
and marks dropped, presentation forms expanded, Arabic yeh/kaf to Persian, ZWNJ to space, digits to ASCII), then the F5
canonicalization; CER = Levenshtein / reference length. What search sees is what is scored. The fold hides Arabic
yeh/kaf and ZWNJ choices from the CER; their raw counts are reported per page (`orthography`).
**Control.** The same-day EN twins, same tier and dpi. zh compared a historical RU number because no same-day RU silver
existed; authored twins make a same-day control possible, and the zh bar is kept as the historical absolute clause.

**Control validity (review m2).** The EN twins are a valid control only while their median CER is at most the RU
clean-set median 0.0173; above it the run reads **CONTROL-INVALID** (a no-reading verdict).

**SERVED-ADEQUATELY** (per alias) iff 10 + 10 pages are scored, the control is valid, and all hold: `median fa CER <= 0.0519`
(3 x the RU clean-set median 0.0173, the zh pack's bar, labelled historical), `median fa CER - median en CER <= 0.035`
(**derived**, not calibrated: the zh band 0.0519 - 0.0173 restated as a deficit against the same-day twins; the owner line
gives both medians, not only the deficit), the two **sanity clauses, uncalibrated, registered before the tag (Fable FULL
review, D-164): "fa pages with CER above 0.15 or an unreadable layout number at most 1 of 10, and at most the en count
plus 1; the fa - en median over the medium-tier pages is at most 0.10."**, and zero `length` / `repetition` finishes on fa
pages. Else **NOT-ADEQUATE** / **INCOMPLETE** / **CONTROL-INVALID**. Why the sanity clauses: the median alone read
SERVED-ADEQUATELY with 4 of 10 pages fully missed and 6 perfect, and with all 3 medium-tier pages at CER 0.60 (the
review's two known-bads, now C3 rows). Reported: CER only (no WER), max CER, the bad-page counts, the medium-tier medians,
Picture flags, layout failures, completion tokens per page, and (review m4, report-only) fa token recall: the share of the
reference's folded tokens found in the output.

**The rule's own simulation (zero cost).** `ocr-rule-sim` draws each page's errors as Binomial(page characters, rate x tier
factor; medium 2x), a missed page as CER 1.0 with its layout unreadable, and applies the whole rule per run, 2,000 runs
per point (`eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-ocr-rule-sim/ocr-rule-sim.out`): P(SERVED-ADEQUATELY)
1.000 at fa 0.005 / 0.010 / 0.020 per-character rates with en 0.005, 0.887 at fa 0.030 (an edge, not decisively read);
P(not SERVED-ADEQUATELY) 1.000 at fa 0.060, 1.000 with every medium-tier fa page at 0.30, 0.980 with each fa page missed
with probability 0.45; 0.857 at 0.30 and 0.473 at 0.15 — a model that misses 15-30 % of Persian pages is not decisively
read by this rule on 10 pages and is reported so.

REV.10. (a) Moved by how faithfully the alias transcribes printed Persian. (b) Also moved by the degradation draw
(tier-matched twins absorb it), the fonts (Noto Naskh vs the Latin face), block order (one heading + one paragraph per
page: no columns or tables, by design), a hyphenated Latin designator wrapped across a line end (seen in the trial render;
a character or two on either arm), and the fold (declared above). (c) Nearest real emission: zh sitting 1, median CER
0.0144 against the same 0.0519 bar on km-ocr (`eval/reports/session-65/e9-b2/p-ocr/`); not computed for fa. (d) Synthesized
outputs: the page text PASSES; words in visual order, every ninth letter dropped (CER 0.08), empty output, one page cut
at the cap, 4 of 10 pages fully missed with 6 perfect, and all 3 medium-tier pages at CER about 0.60 FAIL (C3).

## 5. P-FIGURE-FA (`km-ocr` through the figure stage's call)

**Call.** `figure_stage.prepare_figures` calls `ctx.llm.ocr_page(image, prompt=..., max_tokens=...)` with no model, so the
alias is `km-ocr` (`LLMClient.ocr_page`'s default). The probe makes exactly that call: `load_figure_prompt` (the deployed
`[ocr].figure_prompt_path`, today `prompts/ocr/figure-v2.md`), `render_figure_prompt(template, "fa")` (target Persian; "en"
for the twins), `_figure_max_tokens`, the read timeout; then the stage's own post-processing: `normalize_ocr_markdown`,
`parse_figure_output`, per-half typography and CR fold; `safe_for_canon` is reported. No cut-retry (a cut is recorded).
**Inputs.** 12 authored figure cards (a bordered card: a title and four `label: value` rows), Persian and English twins,
rendered locally by headless Chrome screenshot (`RENDER.md`).

**SERVED-ADEQUATELY** iff 12 + 12 answers are recorded and all hold: `fa parsed >= 11` of 12 (sanity floor) and
`fa parsed >= en parsed - 1` (calibrated); `median fa transcription CER <= 0.10` (sanity floor; an unparsed answer scores
1.0) and `median fa CER - median en CER <= 0.035` (derived, as section 4's); at least 11 of 12 fa descriptions pass the fa
answer-language clause of the fa-scope kit (Arabic-script share >= 0.30, zero Cyrillic, zero Han, zero Arabic yeh/kaf).
Else **NOT-ADEQUATE** / **INCOMPLETE**.

REV.10. (a) Moved by whether the served model honours the two-section contract on a Persian figure, transcribes its printed
Persian, and describes it in Persian when the v2 prompt names Persian. (b) Also moved by the prompt (stamped by sha), the
card layout (simple, one reading order), the parser (production's), and the fold. (c) No real figure emission in Persian
exists; the FC-2 record (509 of 514 ru figures described in English under v1) is why the description clause exists, and it
is the v2 prompt's behaviour on Persian that is read, honestly attributed. (d) Synthesized answers: both sections in
Persian with every line PASS; no markers, an English description, and a title-only transcription FAIL (C3).

## 6. What would invalidate a reading (named in advance)

An alias answering on the wrong family; a visual dimension other than 1024; a compared identity field that moves
(VOID); a run that did not record every unit (INCOMPLETE); `[extraction].guided_json_enabled` false (refused); renders
made twice or between runs A and B (the medium-tier images are not byte-reproducible, FA-23 section 5: the image sha256s
are in every header and `twin` reads NO READING when they differ between A and B); a render whose fa page did not embed a Noto Arabic face
(`RENDER.md` checks it); `[ocr].capture_cut_bodies_dir` set (refused); any edit to this file after a number exists.

## 7. Cost at the sitting (computed by code)

`eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-cost/cost.out`: 216 calls over both runs (ceiling 232 with the
extract empty-length retry), per alias: km-embed-text-ingestion 58, km-embed-visual-ingestion 14, km-extract-1 + -2 16
(ceiling 32), km-ocr 88, km-ocr-dots 40; plus 28 identity reads; wall about 154 s of model time over both runs at the
km.toml fallback caps (historical serial per-unit times scaled by the width; an estimate, not a bar). Add the renders
(RENDER.md, minutes) and a `--limit 1` rehearsal per leg (BG.15).

## 8. Consequence and the twin

A is the reading of record. A and B with different verdicts, a no-reading verdict on either (INCOMPLETE, VOID,
CONTROL-INVALID), or a pair whose probe, pack inputs, images or request shape differ, or whose runs are not A then B,
read **NO READING** (`twin`, which names the reason). Each probe's reading applies to its alias(es) only.

=== TEST CARD ===
C0 DECISION
  PASS -> record OI-868's ingestion half as discharged for that alias on Persian, cited by the Farsi gate packet (Q19) as served-set evidence beside the retrieval half
  FAIL -> file the alias's Persian finding in open-items with its failing clauses and carry it into the Farsi gate packet as risk R-F3 for the owner; no lever moves
  NO READING -> keep OI-868's ingestion half open for that alias and re-run this probe at the next ingestion sitting, naming the cause (incomplete, void (identity move or a think block), control invalid, or twin disagreement)
C1 IRRELEVANCE AUDIT
  IRRELEVANT-PAIRS: an OCR or figure answer differing only by ASCII vs Persian digits, ZWNJ vs space, bidi marks, NBSP, a line wrap, or Arabic vs Persian yeh/kaf scores the same (production's FTS fold; the yeh/kaf count is reported, not hidden); an extract quote differing only by ZWNJ vs space, or with wrong model offsets, grounds the same; a scaled embedding vector scores the same
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C1 P-OCR variant zwnj_as_space: CER equal to the original=1
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C1 P-OCR variant arabic_yeh_kaf: CER equal to the original=1
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C1 P-OCR variant wrapped: CER equal to the original=1
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C1 P-EXTRACT variant zwnj_as_space: grounded count equal to the original=1
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C1 P-EXTRACT variant offsets_wrong: grounded count equal to the original=1
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C1 P-EMBED vector scale: scores equal to the original=1
  ATTRIBUTION: every NOT-ADEQUATE names its failing clauses (scored.json "clauses"); every unit's raw answer, finish reason and per-item scores are in local-only/raw.jsonl
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING ATTRIBUTION P-OCR KNOWN-BAD one fa page cut at the token cap: failing clauses=['fa_no_bad_finish']
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING ATTRIBUTION P-FIGURE KNOWN-BAD fa descriptions in English: failing clauses=['fa_description_language']
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING ATTRIBUTION P-EXTRACT KNOWN-BAD one fa batch truncated (schema-invalid): failing clauses=['fa_schema_valid']
C2 CORPUS FITNESS
  ITEM AUDIT: every Persian string in standard letters (zero Arabic yeh/kaf), every recall gold in the pool and no query a substring of its gold, every passage and figure with its English twin, the scan seed of record drawing light and medium only, the generated sources and inputs pinned by sha256
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C2 PACK AUDIT: fa_pairs=60
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C2 SCAN SEED of record=20268598
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/render-check.out#FA-ING RENDER-CHECK   font CAAAAA+NotoNaskhArabic-Regular
  COUNTS: 60 fa/en pairs (30 with ru), 30 recall queries, 10 visual pages x 3 languages, 16 passages x 2 languages (8 batches), 10 OCR pages x 2, 12 figures x 2
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING C2 SOURCES generated=54
C3 PASSABILITY
  KNOWN-GOOD PASSES: synthesized outputs (R-139-13): aligned vectors, twins nearest, substring quotes, the page text itself, both figure sections in Persian with every line — each passes its probe's whole rule
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-EMBED KNOWN-GOOD fa vectors aligned with their en pairs: whole rule PASS
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-VISUAL KNOWN-GOOD each fa page nearest its en twin: whole rule PASS
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-EXTRACT KNOWN-GOOD quotes are passage substrings: whole rule PASS
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-OCR KNOWN-GOOD the page text itself as markdown: whole rule PASS
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-FIGURE KNOWN-GOOD both sections, Persian description, every printed line: whole rule PASS
  KNOWN-BAD FAILS: unrelated fa vectors; every fa page one vector; paraphrased fa quotes; every ninth fa letter dropped; fa words in visual order; fa answers without the markers; 4 of 10 fa OCR pages missed with 6 perfect; all 3 medium-tier fa OCR pages at CER about 0.60 — each fails its probe's whole rule
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-EMBED KNOWN-BAD fa vectors unrelated to every en pair: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-VISUAL KNOWN-BAD every fa page the same vector: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-EXTRACT KNOWN-BAD fa quotes paraphrased, not in the passage: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-OCR KNOWN-BAD every ninth fa letter dropped: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-OCR KNOWN-BAD fa words in visual (reversed) order: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-FIGURE KNOWN-BAD fa answers without the marker lines: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-OCR KNOWN-BAD 4 of 10 fa pages fully missed, 6 perfect: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING P-OCR KNOWN-BAD all 3 medium-tier fa pages at CER about 0.60: whole rule FAIL
C4 REPEATABILITY
  P_SAME_KNOWN_BETTER: 0.994 — the binding count bar (figure parsed / description 11 of 12) at a per-item ok rate of 0.99 (exact binomial); at 0.97 it is 0.951 and at 0.95 0.882: a model below 0.97 per item is not decisively read on P-FIGURE-FA and is reported so; the visual 9-of-10 bar reads 0.996 at 0.99
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING DECISIVENESS figure 11/12: P(pass | per-item ok rate 0.99)
  P_SAME_KNOWN_WORSE: 0.980 — the figure bar fails at a per-item ok rate of 0.60 (0.842 at 0.75), the visual 9-of-10 bar at 0.954; the embed recall floors are NOT decisively read on the worse side (fa_fa R@1 >= 18/30 fails with 0.422 at a per-query rate of 0.60, fa_en R@5 >= 21/30 with 0.824), so on P-EMBED-FA a worse model is read by the same-day control clauses, not the floors; the OCR rule's per-character simulation fails a fa leg that misses each page with probability 0.45 at 0.980 (0.857 at 0.30, 0.473 at 0.15: not decisively read there); the continuous clauses (cosine, grounding, CER) carry no binomial and their repeatability is read by the twin
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING DECISIVENESS figure 11/12: P(fail | per-item ok rate 0.6)
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-ocr-rule-sim/ocr-rule-sim.out#FA-ING OCR-RULE-SIM known_worse_misses
  RERUN: the self-test twice in separate processes, byte-identical; the OCR rule's simulation passes a known-better OCR (fa and en 0.005 per character) at 1.000; the live legs run twice (A, B) on the same renders and a verdict disagreement, or a pair whose images or inputs differ, is NO READING
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-rerun-cmp.txt#FA-ING RERUN two runs byte-identical=1
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-ocr-rule-sim/ocr-rule-sim.out#FA-ING OCR-RULE-SIM known_better
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING TWIN rule A/B: agree-ok=SERVED-ADEQUATELY disagree=NO READING
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING TWIN inputs: same images=SERVED-ADEQUATELY re-rendered images=NO READING
  DETERMINISTIC SCORING: the scorers are integer counts, cosines, Levenshtein and production's deterministic parsers over frozen outputs; run twice in one process, byte-identical
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING DETERMINISM scorers twice byte-identical=1
STAGING
  ZERO-COST: C0-C3 above are shown by the self-test, which makes no model call and reads no database; the live legs cost 216 calls over both runs (ceiling 232), computed by the kit
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-selftest/self-test.out#FA-ING SELF-TEST VERDICT: PASS
    EVIDENCE: eval/reports/session-142/lanes/ing2-inst/b11/probes/fa-ing-cost/cost.out#FA-ING COST TOTAL: calls=216
END TEST CARD
