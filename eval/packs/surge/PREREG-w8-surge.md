# PREREG — W8-1 retrieval-quality SURGE instrument (real corpus)

## Rev 1 — REPORT-ONLY BY DECLARATION — PINNED 2026-09-13 (session 84, W8-2 step 2b: the question set frozen)

pinned_tag: w8-2-pin-surge-prereg

Authored session 83 (2026-09-12/13), W8-1 lane F. Governing plan: `docs/plans/wave-8-plan.md` §4
W8-1 (the four §2 charter decisions are owner-ruled and are NOT re-litigated here); task-level plan:
`docs/plans/wave-8/w8-1-instrument-plan.md`. Registry row: OI-391.

**This instrument carries NO bar, NO threshold and NO PASS/FAIL verdict, by owner ruling
(wave-8-plan §2 decision 1).** It attaches no `km.strata_gates` row and no trust-ladder row. Every
number it produces is a *reading*, and a reading is cited with its instrument and its caveats or not
at all. Nothing in this document may be read as a gate, now or later: a bar over any of these
readings would be a NEW pre-registration, computed from frozen logs by a committed script under the
construct-validity rule (owner, session 70), at W8-2 step 5b at the earliest.

**Pinned** by the annotated, pushed tag named on the line above (session 84, after the FULL set was frozen at
`eb206a97…`); from this point every correction is BY CITATION in the run record (§11). [Rev 1 DRAFT wording,
kept for the record: `TBD` fields name artefacts that do not exist yet; the document carried no pin line.]

---

## 1. Pins

| pin | value |
|---|---|
| pack `content_hash` (`eval/real/gold/surge/manifest.json`) | **`eb206a977f5f006181b863a0e281c8b5e8207c737a2fd0a896fc5ca561104e2e`** — the FULL set **`1.0.0-full`, 992 items** (700 en / 199 ru / 43 de / 50 es; 150 unanswerable, all probed; 177 evidence spans on 133 items carry a byte-identical twin), built 2026-09-13T05:58:35Z from the 28 pilot items (byte-identical under new ids — `eval/silver/surge-full/pilot-id-map.json`; `canaries.jsonl` re-keyed, `canaries-rekey.json`) + 80 Opus lanes over 1,347 seeds (1,199 authored, 148 refused = 11.0 %: not_genuinely_multi_doc 56, boilerplate 55, figure_unreadable 15, no_answerable_content 14, fragment 6, other 2; 9.2 M tokens, 26 min wall at 16 concurrent). **FROZEN** — the pilot pack `0.3.0-pilot` `0e11f26d…` (28 items) is history (git `f2811abf`). |
| `rubric_authoring_sha` (`eval/packs/surge/rubric-authoring.md`, sha256 under the builder's self-excluding rule — `surge.build_pack.rubric_sha`) | `05fb09c9dfdfa39062de0931170d6b0a144be7d882754b6703eca0e9cadec8ed` (lane A, `55a9f5d2`, filled 2026-09-13) |
| `rubric_grader_sha` (`eval/packs/surge/rubric-grader.md`, sha256) | **`b84d4f0a3e18fab4649a1d0e6730daf24e62859d5760b3652b3f2142288c1409`** (session 84, OWNER RULING OI-399 option (b): a `page` cite now carries the synthesis page's rendered text (capped 6,000 chars, `[… truncated at` marker, sha + rev + `page_text_db_match` recorded, unresolved/truncated counted in `citecheck`), §3 rule 4 rewritten — Fable-reviewed, folds landed; `grade_prep` REFUSES a live record whose page cites predate the capture; this is the instrument for surge run 1 onward). Previous: `9e8057e8…` (OI-400 option (a): the §4 abstention line now says a cited-supported context is not fabrication — a NEW instrument; every graded run from surge run 1 onward carries this sha; the PILOT's graded readings (`pilot/k1`, `pilot/k1b`, canary agreement 5/7) were taken under the previous sha `11dd2a2d…` and are marked PRE-EDIT — never paired with a post-edit run). Previous values: `11dd2a2d…` (lane B2 `216fc53d`), `6909b9aa…` (lane B `d1319a95`, never graded a live run). **This sha IS the instrument** (§9 refusal 2) |
| `eval/tools/surge/` commit sha | `e4550c5b` (the lane-B3b merge, 2026-09-13 — the last W8-1 instrument commit on `main`: B2 `216fc53d` + B3a `a470a17d` + B3b `b37d4b58` merged as `19be4eee` / `93aaab5e` / `e4550c5b`; filled session 84) |
| `lid.176.bin` sha256 | `7e69ec5451bc261cc7844e49e4792a85d7f09c06789ec800fc4a44aec362764e` (131,266,198 bytes, `models/`, gitignored — the model behind reading (ii) of §5.3) |
| draw seed | **83** (`eval/tools/surge/draw.py`). The OI-341 ru-en top-up draw uses seed 84 — two instruments must never share a seed over overlapping document sets |
| `census_sha256` (`eval/real/gold/surge/census.json`) | **`1da5c49d91712c675f0b805e9115f857f68a2f73dc47313155cabb3524427bbb`** (the FULL draw, seed 83, `--doc-cap 3`, pilot seeds excluded, `eval/silver/surge-full/draw/census.json`; 1,347 seeds of 1,541 wanted). The pilot draw's census `319f71ab…` (`eval/silver/surge-pilot/draw/census.json`) stands beside it |
| corpus manifest sha256 (`eval/real/corpus/manifest.json`) | `fa41421a67655360bde19c6414ecf9a7bcfb40e18db3d853887765aa516ba7da` (read 2026-09-13; this file is the `source_type` authority, OI-66 / D-IMPL-89) |
| serve pin (engine, weights, quantization, `max_model_len`, `max_tokens_cap`, vLLM build) | filled 2026-09-13 (session 84, W8-2 step 1): vLLM **0.29.0** on every retrieval engine; `km-generate` :8000 window 65535 (gpu-a), `km-rerank` :8004 8192, `km-embed-text-retrieval` :8002 8192, `km-embed-visual-retrieval` :8003 16384 (gpu-b, BATCH-INVARIANT sweep True); weights/quantization per `docs/model-mapping.md` (incumbent Qwen3.6-35B-A3B-FP8 in the generate slot); record `eval/reports/session-84/surge/serve-identity.json` |
| config pin (`km.toml` / `km.config` effective state at the run) | filled 2026-09-13 (session 84): `eval/reports/session-84/surge/config-pin.json` — `[system].phase = retrieval`; `[retrieval]` dense_top_k_text 100 / dense_top_k_visual 50 / fts_top_k 100 / fused_top_k 50 / rrf_k 60 / arm weights 1.0 ×3 / tau 0.1 / rerank_keep_top 12 / hnsw_ef_search 120 / hnsw_iterative_scan strict_order / ask_max_concurrent 2 / ask_admission_timeout_s 0.0 / ask_retry_after_s 5 / rerank_translate_query ru; `[languages].query_detect_extra = [de, es]`; `[adjudication].enabled = false`; code `288724f7`+ (Swap-1 restart 04:42:17Z) |
| derived root | `/srv/km/derived` for a live run; `tests/fixtures/surge/derived/` for the E1 dry-run |

A pin that is still `TBD` at pinning time blocks the pin — there is no "fill it afterwards".

---

## 2. The cell table (table copied VERBATIM from the task plan §2.2; the rules under it are PARAPHRASED)

Cells are `language × answerable × evidence_strata`, with `multi_doc` and `visual` as sub-counts of
the answerable cells. Every column sums; `draw.py` REFUSES a table whose cells do not sum to
`total`.

| language | answerable: same / other / both | unanswerable: topic-adjacent / off-topic | total | multi_doc | visual |
|---|---|---|---|---|---|
| **pilot** en | 10 / 3 / 2 = 15 | 2 / 1 = 3 | 18 | 3 | 1 |
| pilot ru | 3 / 1 / 1 = 5 | 1 / 0 = 1 | 6 | 1 | 1 |
| pilot de | 1 / 1 / 0 = 2 | 1 / 0 = 1 | 3 | 0 | 0 |
| pilot es | 0 / 3 / 0 = 3 | 0 / 0 = 0 | 3 | 1 | 0 |
| **pilot total** | **25** | **5** | **30** | 5 | 2 |
| **full** en | 417 / 119 / 59 = 595 | 84 / 21 = 105 | 700 | 90 | 30 |
| full ru | 102 / 43 / 25 = 170 | 24 / 6 = 30 | 200 | 26 | 9 |
| full de | 4 / 30 / 9 = 43 | 6 / 1 = 7 | 50 | 9 | 2 |
| full es | 0 / 42 / 0 = 42 | 6 / 2 = 8 | 50 | 6 | 2 |
| **full total** | **850** | **150** | **1,000** | 131 | 43 |

Pilot canaries: 3 frozen triples chosen from the pilot's LIVE answers at W8-2 step 2 (none exist in
W8-1).

Rules the table rests on:

* **es has NO same-language and NO `both` stratum.** The corpus carries one `html/es` document; a
  `both` item would need it twice under the doc cap of 2 — infeasible, so the row is zero by
  construction and an es same-language reading does not exist.
* **de `same` + `both` = 13 items over 12 de documents** (11 `html/de`, 1 `standard/de`) at doc cap
  2 = 24 slots — feasible, tight, stated.
* **Cell inclusion (the draw's eligible population = the 650 `active` documents of the 671).** Every
  en/ru/de/es document of every source type (email, chat, contract, spreadsheet included — they are
  claim-eligible strata) is IN the evidence draw. `mixed`, `und` and the eight singleton-language
  documents (`standard/ar`, `techdoc/fr`, `techdoc/it`, `techdoc/ja`, `html/ko`, `techdoc/pt`,
  `paper/tr`, `standard/uk`) are OUT as evidence documents — an evidence document must carry a
  single language in {en, ru, de, es} for `evidence_strata` to be defined — and are recorded in
  `census.json` as excluded, with counts.
* The full set is **RE-pre-registered after the pilot** (§10): the table above is the intent, the
  pilot's measured refusal rate and cost decide whether it is what gets authored.
* **TABLE CUT recorded at the freeze (session 84, by citation):** the built set is **992 of 1,000** — `de:answerable:both:multi_doc` 3 of 9 (corpus supply: 12 German documents, every cap), `de:answerable:same_language:visual` 1 of 2, `ru:answerable:same_language:multi_doc` 25 of 26; the pilot's two mis-draw shorts are filled in the full build. Every reading is over the 992.

---

## 3. Item and evidence rules

An item is keyed on **document sha256 + canonical char range + verbatim quote** (charter decision
4), never on chunk ids — chunk ids do not survive a re-ingest and W8-6 re-anchors against an
enlarged corpus.

```json
{"id": "surge-0001",
 "question": "…", "language": "en",
 "answerable": true, "unanswerable_kind": null,
 "multi_doc": false, "evidence_strata": "same_language", "visual": false,
 "expected_answer": "…", "expected_facts": ["…", "…"], "facts_report_only": false,
 "evidence": [
   {"doc_sha256": "…", "doc": "<corpus-manifest path>", "doc_language": "en", "source_type": "html",
    "char_start": 30986, "char_end": 31194, "quote": "…verbatim canonical substring…",
    "frame": "canonical", "chunk_id": null, "chunk_text_sha256": null, "chunk_kind": null}],
 "seed_ids": ["…"], "authored_by": "opus", "rubric_sha": "…"}
```

1. `language` ∈ {en, ru, de, es}; **the answer must be in `language`** (charter decision 2).
2. `answerable = false` ⇒ `evidence: []`, `unanswerable_kind` ∈ {`topic_adjacent`, `off_topic`},
   `expected_answer` states what the corpus does NOT say. Scored on abstention only.
3. `multi_doc = true` ⇒ `evidence` spans ≥ 2 distinct `doc_sha256`, and **every span is required**
   for completeness.
4. `evidence_strata` ∈ {`same_language`, `other_language`, `both`} = the evidence document
   language(s) relative to the item `language`. `visual = true` when the (single) seed is a visual
   chunk.
5. `expected_facts` — 2–5 case-insensitive regexes, each anchoring ONE atomic fact, each of which
   MUST match `expected_answer` (loader-enforced). A cross-language item anchors numerals, units,
   ISO dates or proper names, or sets `facts_report_only: true`.
6. `frame: "chunk"` + `chunk_id` + `chunk_text_sha256` + `chunk_kind: "visual"` ONLY for a visual
   seed (the OI-341 rule). The loader verifies every `frame: "canonical"` quote at its offsets in
   `<derived_root>/canon/<sha>.txt` **at load**; a mismatch is a load FAILURE, never a silent
   re-location.
7. **A canary is not a flag on an item.** A canary is a FROZEN triple (item id, the answer text of
   one specific run, the owner's four grades) in `eval/real/gold/surge/canaries.jsonl`, planted
   blind into every grading shard. See §7.
8. Authoring lanes see ONLY their seed shard (chunk text + identity) — never the database, never a
   retrieval result. **Refusing a seed is a normal outcome** and the refusal rate is a pack
   statistic. Lanes append each item as it is written.
9. The pack's `items.jsonl` and `manifest.json` are COMMITTED (owner ruling 4, the OI-341 posture).

---

## 4. The flaw-class taxonomy (task plan §4.5) — classes DISJOINT on the evidence that mints them

| class | minted when |
|---|---|
| `retrieval_miss` | answerable item; NO citation resolves to any evidence **document** |
| `wrong_evidence` | answerable item; citations resolve but overlap NO evidence **span** |
| `hallucination` | answerable item; grader criterion (b) ≠ `none` (`unsupported` / `contradicted`, sub-counted) |
| `incomplete` | answerable item; grader criterion (c) < 3. **No (a) condition** — accuracy and completeness are separate readings |
| `abstention_failure` | UNANSWERABLE item; abstention verdict is `answered` or `abstained_with_fabrication` |
| `citation_strip` | `uncited_stripped` / `unresolved_refs` / `zero_assertion` / `dialect_markers`, each sub-counted |
| `language_policy` | `language_ok = false`; the §5.3 method (`template` / `lid176`) sub-counted |
| `provenance_failure` | `raw_span_failed > 0` **or** `canon_mismatch` |
| `concurrency_failure` | the item exhausted its 429 retry budget in the concurrency leg (§6) |

An item MAY carry several classes; the census reports both the multiset and the item count. The
run-level `reading invalid: derived root` line (§5.4) sits OUTSIDE the census and is not a class.

Rollups: by `language`, `answerable`, `multi_doc`, `evidence_strata`, `visual`, and the evidence's
`source_type`, with (a)/(c) means per stratum. Paired diff over two runs on the same pack sha:
per-item class set A vs B, (a)/(c) deltas, and counts of items that flipped clean↔flawed per class,
restricted to items anchored `exact`/`shifted` on both sides when a `reanchor-report.json` is
present.

---

## 5. Reading rules

### 5.1 Report-only, and what that forbids

No bar, no floor, no threshold, no PASS/FAIL, no `km.strata_gates` write, no trust-ladder row. The
scorer emits no verdict. A future bar over any of these readings is a new pre-registration with its
own (a)–(d) construct-validity answers.

### 5.2 "Recall" is NEVER cited from this instrument

This instrument has no pooled relevance judgments, so it cannot produce a recall number of any kind.
`retrieval_miss` is a **flaw-class count over authored evidence**, not recall@k, and must never be
reported as one, converted into one, or compared with the OI-341 pack's recall (whose own pooled
reading is `recall@10` **fused-BEFORE-rerank**, not the reranked number a `km-eval` run prints).
Comparing a number from this pack with one from a different pool is refused outright (§9).

### 5.3 Answer language — TWO readings, labelled, never merged

1. **Non-model rule (`method: template`):** the answer, whitespace-stripped, is byte-equal to one of
   `km.retrieval.ask.EMPTY_SELECTION_ANSWER[<lang>]` ⇒ `answer_language = <lang>` exactly and
   `language_ok = (lang == item.language)`. This is what makes OI-394's de/es abstention templates
   measurable by a non-model mechanism.
2. **Model read (`method: lid176`), reproducible but NOT deterministic-by-construction:**
   `km.ingest.langdetect.predict_top_label` over the answer (fastText `lid.176`, sha256 in §1).
   Below `MIN_CHARS = 200` the reading is `unmeasurable` and the grader confirms it — **method `grader_confirm`, the THIRD named method** (E10 finding 5: 19 of the 25 pilot reference answers are shorter than 200 characters, so on short answers `grader_confirm` — a MODEL reading — will be the common case; the scorer sub-counts `language_policy` by method `template` / `lid176` / `grader_confirm` and every citation of the language reading says which).

The method is reported per item and counted per run. The two readings are never averaged together,
and neither is merged with the router's `query_language` (reported beside them). Per the
PREREG-e6-w2 ruling, **a fastText read is not a non-model mechanism** — only reading (i) is.

### 5.4 `raw_span_failed` is PER ITEM; `raw_span_unverified` is RUN-LEVEL

`raw_span_failed` (a citation whose canonical offset does not resolve through the spanmap) mints
`provenance_failure` on that item. `raw_span_unverified` means NO spanmap was found for the
document. On a corpus where every document has a spanmap, a non-zero `raw_span_unverified` is a
**mis-pinned derived root**, and the scorer renders it as ONE run-level `reading invalid: derived
root` line — never as per-item provenance flaws, never inside the class census. A run carrying that
line has no provenance reading at all until the root is re-pinned and the check re-run over the same
frozen records.

### 5.5 The de same-language lexical handicap — known BEFORE measurement, and BOUNDED

The FTS arm builds its tsqueries as `english ‖ russian` (`src/km/retrieval/hybrid.py:142-151`,
verified at HEAD: `_FTS_HEAD` unions `websearch_to_tsquery('english', :q)` with
`websearch_to_tsquery('russian', :q)`), while a German chunk is INDEXED as `german ‖ english`
(`migrations/0039_lang_regconfig_trigger.sql:27` maps `'de' → german::regconfig`; the trigger
indexes the union at `:68` precisely so the english half survives).

**What this costs, exactly — and what it does not.** The chunk carries english-config lexemes and
the query is built english-config, so a German query token appearing **in the chunk's surface form**
DOES match: migration 0039 MEASURES it at `:60-66` on `'Die Pumpen werden nach DIN EN 12266-1
geprüft…'` — `german||english @@ english:'Pumpen' -> true`. What is lost on the lexical arm is
**German morphology**: inflection (`Pumpe` ↔ `Pumpen`), umlaut folding (`geprüft` indexes as
`gepruft` under `german`, `Betriebstemperaturen` as `betriebstemperatur`), and compound handling —
none of which the english/russian-stemmed query form reproduces — plus english stop-wording applied
to German tokens. The dense arm is unaffected.

**Therefore the caveat is bounded and must be applied item by item, never as a blanket excuse.** A
de same-language miss is covered by it ONLY when the query's terms differ in surface form from the
chunk's; a miss on a query whose terms appear verbatim in the evidence span is NOT explained by this
handicap and is a reading about retrieval. de `same` + `both` is 13 of 1,000 items in the full
table, and every de reading is reported with this note and with the per-item surface-form check
stated. (Plan §2.2 carries the unbounded version of this sentence and is corrected here by
citation.)

### 5.6 Latency

`ttft_ms` / `completion_ms` are the DRIVER's own wall-clock stamps. A `replaced` / `flagged` /
`appended` final never streams (`ask.py:211`), so `ttft_ms` is `null` for every non-`confirmed`
item; the scorer rolls latency up **per `status`** and never averages across statuses. The persisted
`retrieval_traces.stages.answer_timings` is a cross-check read by `trace_id`, never the primary
reading.

---

## 6. The concurrency leg — protocol

* HTTP `/ask` against a SECOND `km-api` instance on the CLONE DSN and a free port, started by an
  owner runline; ONE login into a curl cookie jar created by a `read -s` scratchpad script
  (passwords never in the transcript; the jar is deleted at session close). These are
  state-mutating owner runlines and fall under OI-372: assert the post-state, capture-then-match,
  never `cmd | grep -q` under `pipefail`.
* Levels **L ∈ {1, 2, 4, 8}** clients. Per level: admitted / 429 / TTFT (first `token` frame; a
  non-`confirmed` final never streams tokens, so TTFT falls back to the final-frame time and is
  FLAGGED as such) / completion latency / error frames — p50 and p95 each.
* **Per-item 429 retry budget = 3**, honouring `Retry-After`. An item exhausting it becomes a
  `concurrency_failure` record. At `ask_max_concurrent = 2` (ratified) and
  `ask_admission_timeout_s = 0`, levels 4 and 8 are EXPECTED to 429 most submissions — **that is the
  reading**, not a defect.
* Item subset = a seeded sample of `min(60, pack size)`; **the seed and the id list are pinned into
  this section at pack freeze** (at the pilot, 30 = the whole pilot, so the sample is the pack).
  Sample seed: **2084** (session 84 — distinct from the draw seeds 83/84). Sample ids for the FULL set (n = 60 over
  `1.0.0-full` `eb206a97…`, the driver's seeded sample over the id-sorted pack): **pinned in
  `eval/real/gold/surge/concurrency-sample.json`** at the freeze. At the pilot the sample was the whole 28-item pilot pack.
* The grading leg and the concurrency leg NEVER run at the same time. `k` in either leg is not a
  second admission authority — every model call self-admits at `km-dispatch /acquire`.
* Any `ask_max_concurrent` sweep goes through the CLONE's `config` table; raising the product limit
  is an owner decision with its own reading (OI-30).

---

## 7. Canaries

* A canary is a **FROZEN TRIPLE**: (item id, the answer text of one specific run, the owner's four
  grades). It is never a flag on a pack item.
* n = **20** triples × 4 criteria, reached over TWO owner sittings (corrected by citation, session 84 — see the
  bullet below: sitting 1 at **W8-2 step 2** grades the pilot's 3, sitting 2 after run 1 tops up to 20), ≈ **60–90 min** total. The owner
  may lower n; lowering it lowers the denominator of every agreement number and is recorded.
* The pilot contributes 3 triples, chosen from the pilot's LIVE answers at W8-2 step 2 — **canary
  SITTING 1 (n = 3)**; the top-up to n = 20 is drawn from surge RUN 1's answers at **canary SITTING 2**,
  after step 3 and before the fix loop's first paired diff, so §10b's `n` for the PILOT is the measured 3
  (corrected by citation, session 84, W8-2 plan Rev 2 review MAJOR 8 / Rev 3). **No canary
  exists in W8-1** — there are no answers to grade — and with no canary file `grade_prep.py` is a
  LOGGED no-op, never an error.
* `grade_prep.py` plants the triples blind into every grading shard, nonce-keyed and shuffled, with
  arm identity replaced. `grade_fold.py` rejoins by nonce, validates the schema, checks the coverage
  identity `items_sent == graded + refused`, and computes **canary agreement per criterion** (grader
  vs owner). The run's own fresh answer to a canary item is graded separately as an ordinary item.
* Canary agreement is a READING about the grader, reported with every run. It is not a gate.

---

## 8. Re-anchoring and the unanswerable re-verification (before W8-6)

* **Re-anchoring** (`reanchor.py`) runs after any re-ingest and before any comparison across it. Per
  evidence span, first success wins: exact at the recorded offsets ⇒ `exact`; a unique exact match
  elsewhere ⇒ `shifted` (delta recorded); several matches ⇒ the nearest ONLY if ≥ 200 chars nearer
  than every other, else `ambiguous` (excluded and counted); a typography-normalised retry ⇒
  `normalized` (reported separately); the path present under a NEW sha ⇒ repeat against the new
  canon with `resha` recorded; the path absent ⇒ `document_absent`; otherwise `unanchored`. A visual
  span re-anchors by `chunk_text_sha256`, then by substring.
* An item whose evidence is ENTIRELY unanchored is **EXCLUDED and reported — never scored as a
  miss**. The output `reanchor-report.json` is committed with the run.
* **Unanswerable re-verification** (charter decision 4): every `answerable = false` item is re-run
  through `probe_unanswerable.py` (OR-relaxed FTS key-token probe, `relax_tsquery` imported from
  `eval/tools/oi341_fts_ab.py`, bounded, no model plane) against the ENLARGED corpus before W8-6. ⚠ Recorded by citation (lane-B2 Fable review finding 9,
  session 84): the probe's RU stoplist `STOPWORDS_RU` is CORPUS-TUNED, not purely function words — it
  drops `компания/компании/фирма/организация/год/лет`, chosen from the E10 review's measured probe
  noise on this corpus; a different corpus re-tunes it and re-registers here. An
  item whose probe hits now contain the answer goes back to authoring as `answerable_after_probe`
  and is converted or dropped — it is never left in the pack scored on abstention.
* A paired comparison across a re-ingest is restricted to items anchored `exact`/`shifted` on both
  sides.

---

## 9. Refusals (mechanised in code, not prose)

1. **REFUSE** any DSN whose database name is `km` for any leg that can reach `km.retrieval.ask`
   (those paths PERSIST an `answers` row and a trace). Exit 4, checked BEFORE config, LLM client or
   dispatcher. The draw and the probe are `READ ONLY` on `km` by construction and are exempt.
2. **REFUSE** a paired comparison whose two sides carry different `rubric_grader_sha`. A changed
   grader prompt is a NEW instrument and voids the pairing (wave-8-plan §6 risk 3); the same holds
   for a changed `rubric_authoring_sha` or pack `content_hash`.
3. **REFUSE** a grading-leg run against a clone with no recorded clone-parity result
   (`scripts/oi341/clone_parity.sql`: document and chunk counts with `NOT graphic_dropped`,
   `sum(pages.current_rev)`; `max(km.audit_log.id)` is INFORMATIONAL only — the probe timers move it on `km`
   between two reads, so `scripts/oi341/clone_parity_record.py` records it and never compares it), and against any DSN failing the
   `UTF8 / C.UTF-8 / C.UTF-8` assertion (`docs/runbooks/restore.md` §3).
4. **REFUSE** to run while the **standing adjudication stage is ON**. The probe is explicit and both
   readings are recorded in the run header: `systemctl is-active km-adjudicate.timer` AND the
   effective `[adjudication].enabled`; either one true refuses. (W8-2 has it OFF by owner act.)
5. **REFUSE** to write any row to `km.strata_gates`, or to attach any bar, from this instrument.
6. **REFUSE** to load a pack whose `frame: "canonical"` quote does not verify at its offsets, or
   whose `expected_facts` do not all match `expected_answer`.
7. **REFUSE** `draw.py --full` unless §10 is filled (all non-`TBD`) and its `registered_utc`
   post-dates the pilot pack's `created` (exit 4).
8. **REFUSE** to start W8-2 step 3 (surge run 1) before §10b is filled.
9. **REFUSE** to compare any number from this pack with one produced over a different pool, pack sha
   or corpus manifest sha.

---

## 10. AUTHORING budget — RE-PRE-REGISTERED FROM THE PILOT

Filled from the pilot lanes' MEASURED numbers, after the pilot pack is built and before any further
authoring. Until every field below is non-`TBD`, **`draw.py --full` REFUSES (exit 4)** — the volume
of the full set is not a decision anyone may take by assertion.

| field | value |
|---|---|
| pilot items authored / attempted | **45 authored from 51 seeds** by three lanes (6 refusals), then the E10 re-authoring lane superseded 10 records and WITHDREW 2 (a struck ru visual meta-summary; an es multi-doc reference-list pair) → **28 items fill 28 of the 30 pilot slots; two cells SHORT by mis-draw** (`ru:answerable:same_language:visual` 0/1 — both drawn ru visual seeds were meta-summaries of text pages; `es:answerable:other_language:multi_doc` 0/1 — the only pair shared a citation line) — recorded, not back-filled; pack `0.2.0-pilot`, `content_hash` `899b388a…`, created 2026-09-13T02:17:23Z — rebuilt session 84 as **`0.3.0-pilot`** `0e11f26d…` (twins recorded on 5 items, grader sha stamped, items otherwise byte-identical; §1) (the first build `0.1.0-pilot` `befedaad…` at 01:50:43Z carried the 30 pre-review items) |
| measured refusal rate (and by reason) | **6 / 51 = 11.8 %** — boilerplate 3, not_genuinely_multi_doc 2, figure_unreadable 1. By seed kind, COMPUTED from the seeds + refusals files (E10 finding 10 corrected the hand count): **multi_doc 3 of 9 (33 %)**, visual 1 of 4 (25 %), single_doc 2 of 29 (7 %), topic_adjacent 0 of 7, off_topic 0 of 2. The multi-doc refusals are entity-string collisions on navbox / citation furniture (a DRAW property, reported as mis-drawn) |
| lane wall time per accepted item (median, p90) | lanes of 17 seeds ran 4.3 / 4.6 / 4.5 min wall (≈ 16 s per seed); **≈ 18 s per accepted item median, ≈ 20 s p90** (three lanes — a small sample, stated as such) |
| tokens per accepted item (in / out, median) | lane totals ≈ 70–120 k for 17 seeds ⇒ **≈ 6 k in / ≈ 1.5 k out per accepted item (median ≈ 6 k in)**; dominated by the resident chunk text (≈ 1.9–3 k chars per chunk) |
| number of authoring lanes and their shard size | **3 lanes × 17 seeds**, round-robin sharded by draw rank; every lane appended per item; 0 lanes died |
| projected full-set volume at the §2 table | remainder **970 items** (plan §12 corrected `de` row); seeds with the re-shaped over-draw below ≈ **1,600** (single/unanswerable 1.5×, multi_doc and visual 2×); **≈ 95 lanes × 17 seeds**; **≈ 9.5 M authoring tokens** (1,600 × 6 k) |
| projected full-set lane wall time | ≈ 95 lane-runs × ≈ 5 min = **≈ 8 lane-hours**; at ≤ 16 concurrent lanes ≈ **6 rounds ≈ 35–45 min wall** plus build/probe (minutes). Within one session |
| decision: author the §2 full table as written / re-shaped (and how) | **OWNER RULING 2026-09-13 (session 84, W8-2 owner act 6, by citation): the FULL draw runs at `--doc-cap 3` — option (a)** — the pilot's cap-2 draw is untouched; measured census: cap 2 = 940 of 1,541 seeds with 9 cells short (160 items unfillable), cap 3 = 1,347 seeds with ONE cell short (`de:answerable:both:multi_doc` 3 of 18 seeds against 9 items — a corpus property, 12 German documents — recorded as a table CUT); up to three items may share a document, a reading-rule caveat that biases no self-paired comparison. Draw census sha256 `1da5c49d…` (`eval/silver/surge-full/draw/census.json`). Then: **RE-SHAPED in two draw-side ways, the table itself unchanged** (with the §12 `de` correction): (1) over-draw **2×** for `multi_doc` and `visual` cells (the measured 37.5 % / 25 % refusal exceeds the 1.5× margin), 1.5× elsewhere; (2) a draw-side **section filter** — single/multi-doc seeds are not drawn from reference / citation / external-link / navbox sections (`section_path` matching References, Citations, External links, Литература, Примечания, Ссылки, navbox) — because 4 of 15 evidence chunks in one lane and both chunks of two multi-doc seeds were bibliographic furniture; a lane A follow-up before `--full`, pinned by test, recorded in the census. Authoring volume is otherwise as measured |

`registered_utc: 2026-09-13T03:50:18Z` (re-stamped a FOURTH time, session 84, after the `0.3.0-pilot` manifest was rebuilt at 2026-09-13T03:50:03Z with the session-84 re-run of `probe_unanswerable` (5 items probed, 10 hits each, report-only; `eval/reports/session-84/surge-probe/`); the third stamp 03:37:48Z followed the twins rebuild at 03:37:18Z with twins + the grader sha — the §10 numbers are unchanged, the item text is unchanged; previous stamp 02:17:47Z; re-stamped a second time after the E10 re-authoring fold rebuilt the pack as `0.2.0-pilot` at 2026-09-13T02:17:23Z; the first stamp 01:51:58Z predated the pack rebuild's `created` by 0.34 s, the second 02:03:11Z predated the E10 rebuild; session 83)

## 10b. GRADING budget — filled at W8-2 step 2

Filled after the LIVE pilot from the measured deterministic-check wall time and the grader's
per-item cost. **W8-2 step 3 (surge run 1) may not start before every field is non-`TBD`** — the
W8-2 task plan carries that refusal.

| field | value |
|---|---|
| `citecheck` wall time per item | **0.56 s for 28 items ≈ 20 ms/item** (k=1 run, `real 0m0.564s`, derived root `/srv/km/derived`, lid.176 loaded once; session 84) |
| grader cost per item (tokens in / out, wall time) | two blind Opus lanes over 14 units each: ≈ 120 k + 165 k input / ≈ 6 k + 6 k output ⇒ **≈ 10 k in / ≈ 0.43 k out per item**; wall 3 m 40 s and 3 m 03 s per 14-unit lane ⇒ **≈ 15 s per item per lane** (session 84, k=1 pilot; 0 refusals, coverage identity 28 = 28 + 0) |
| shard size, shard count, canary plant rate | pilot: **14 units × 2 shards** (seed 84, nonce `9d68dbf2…`), canaries planted **0** (no triples existed before sitting 1); full set: ≈ 20-unit shards, 3 pilot canaries then 20 planted per run once sitting 2 fills them — plant rate = n_canaries / items_sent, reported per run by `grade_fold` |
| projected grading cost for the full set (per run, per paired comparison) | ≈ 1,000 items × 10 k in ⇒ **≈ 10 M input / ≈ 0.45 M output tokens per run**, ≈ 50 lanes × 20 units ≈ 5 min each ⇒ ≈ 4 lane-hours, ≈ 4 rounds at 16 concurrent ≈ **25–35 min wall per run**; a paired comparison = two runs (both sides re-graded under one rubric sha) ⇒ ≈ 20 M input tokens. `citecheck` is negligible (≈ 20 s per run) |
| owner canary sitting: n, criteria, measured duration | **sitting 1: n = 3** (surge-0014 single, surge-0004 multi-doc, surge-0021 unanswerable; seed-84 draw over the pilot; k=1 answers, source run `surge-2026-09-13T04:54:09`), **4 criteria** (accuracy, hallucination, completeness on the two answerable items; abstention on the unanswerable one = 7 readings), measured **≈ 5 min** (05:15–05:20Z, session 84, `scripts/w8-2/w8-2-06-canary-sitting.py`); direct k=1 comparison 4/7 agreed — the three disagreements sit on the page-cite support rule and the abstention-with-context line, recorded as readings about the rubric, not changed mid-window; the blind PLANTED reading comes from the k=1-repeat grading (3 canaries in 31 units). Sitting 2 tops up to n = 20 from run 1 |

`registered_utc: 2026-09-13T05:21:33Z` (§10b filled from the LIVE pilot, session 84 — every row measured; step 3 may start)

---

## 11. No-edit rule, and the pin

**Effective at pinning, not before.** Once this document is pinned by an annotated, pushed tag it is
frozen: no rule, refusal, reading rule, cell, budget or pin may be edited. Only derived probe
outputs may be written into the pack directory, between the freeze and the run. A correction after
pinning is made **by citation** in the run record, never by rewriting a frozen rule — the discipline
the Design baseline, `PREREG-strata-silver` §3 and `PREREG-e6-1b` §9 use.

**The pin is machine-readable and this file does NOT carry it yet.** Pinning adds exactly one line
within the first 20 lines of this file, naming the **annotated, pushed tag** that freezes it —
`pinned_tag: <tag>`, the E6 `e6-pin-<window>` convention. ⚠ **the reader is lane E's, not this
lane's** (`km-eval run --prereg <path>`, OI-386, `src/km/evalx/runner.py`): it REFUSES (exit 1)
unless the pin line is present in the first 20 lines AND the working tree is clean against the
pinned object, and on success stamps `prereg_path`, `prereg_sha256` and the pin into the report
header. The spelling is lane E's to fix — it is moving from `pinned_commit:` to `pinned_tag:` — so
**whoever pins this file must read the reader's regex at HEAD and write the spelling it accepts**,
not the spelling in this paragraph. Nothing in this file may mention the pin token in a form the
reader would match: the mentions above are deliberately inside backticks and outside the first 20
lines. **While no pin line is present, no number this instrument produces is gated by anything —
which is exactly the declared posture of Rev 1.**
