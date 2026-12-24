# PREREG — W8-4 ZH TRANCHE of the surge instrument (real corpus)

pinned_tag: w8-4-pin-surge-zh

## Rev 1 — REPORT-ONLY by owner ruling (wave-8-plan §2 decision 1) — PINNED 2026-09-22 (session 103) by the annotated tag `w8-4-pin-surge-zh`, after the Fable pre-execution review (r1 READY-WITH-FOLDS, folded) and the pack audit (r1 NOT-READY 1 MAJOR → r2 READY-TO-MERGE); the built pack is 46 of 50, `both` 0 of 4 (§10)

This is the **zh tranche's own pre-registration**, written beside `eval/packs/surge/PREREG-w8-surge.md`
and **never an edit of it**: that file is PINNED and its bytes are unchanged by this lane (pinned by
`tests/unit/eval_tools/surge/test_zh_tranche.py::TestNothingElseMoved`). Everything it registers for
the en/ru/de/es pack stands; this document registers ONLY what the zh tranche adds or changes, by
citation, and everything it does not name is inherited from the pinned file verbatim.

**Report-only.** D-IMPL-278 decision 1: a diagnostic is not a gate. Nothing this tranche produces
becomes a `km.strata_gates` row, a trust-ladder instrument, a bar, a threshold or a verdict; it is
not evidence about zh EXTRACTION quality and not an input to `[languages].first_class` (W8-5 §G).

* Governing plan: `docs/plans/wave-8/w8-4-session-103-row4-plan.md` §2.4 (row 4d).
* Lane plan and probes: `docs/plans/wave-8/w8-4/lane-s-zh-surge-plan.md`,
  `eval/reports/session-103/lane-s/`.
* Instrument code: `eval/tools/surge/` (`draw.py --zh-tranche`, `build_pack.py --cells zh-tranche`).
* Pack directory: `eval/real/gold/surge-zh/` — SEPARATE from `eval/real/gold/surge/`, which this
  tranche never writes to. **Draw directory: `eval/silver/surge-zh/draw/`**, matching the en/ru
  precedent (`eval/silver/surge-pilot/draw/`, `eval/silver/surge-full/draw/` are the tracked draws;
  `eval/real/gold/surge/draw/` does not exist). This is not cosmetic: `.gitignore:60` ignores
  `eval/real/gold/**/*.jsonl`, so a draw written under the pack directory would need a force-add,
  and the row-4 plan's `--out-dir eval/real/gold/surge-zh/draw` would have produced an UNCOMMITTED
  `seeds.jsonl` that `git ls-files` shows as absent (the CLAUDE.md trap). Corrected here.

---

## 1. Pins

| what | value |
|---|---|
| authoring rubric | `eval/packs/surge/rubric-authoring-zh.md`, `rubric_sha256` `ae3163b4d8c5bcb62822105d36ea21ceb08509ab514cc2dc375d849706f62974` — a FORK of `rubric-authoring.md` (`05fb09c9…`, unchanged). This sha is the zh pack manifest's `rubric_authoring_sha`. |
| grader rubric | `eval/packs/surge/rubric-grader.md`, `b84d4f0a…` — UNCHANGED and UNFORKED. ⚠ see §6. |
| draw | `draw.py --zh-tranche --seed 85 --doc-cap 3 --manifest eval/real/corpus/manifest.json --out-dir eval/silver/surge-zh/draw`, executed 2026-09-22T15:05:47Z, rc 0 |
| seed **85**, not 83 | the pinned PREREG's pin rule (`eval/packs/surge/PREREG-w8-surge.md:33`) — two instruments must never share a seed over overlapping document sets. 83 is the surge draw, 84 the OI-341 top-up, and this tranche's `other_language` / `both` seeds are drawn from EN documents both of those already drew over. Recorded at Fable round 1 of the row-4 plan |
| `seeds.jsonl` sha256 | `70fe32a01a1e5dfb342ba7e192ea5dce0777ea7900902e7b64ad87e606fada0e` (78 rows) |
| `census.json` sha256 | `1cb032ed1bd36d6f5d7e9e746d231b5fd46b43feb77122231ef68e0022180208` (the re-run into `eval/silver`; `seeds.jsonl` is byte-identical across both executions, the census differs only in `generated_utc` and `substrate_fingerprint`) |
| pack `content_hash` | **`378b9ee79b0baee3cee27843b03afa7c167e9121f7db53cd1aebc2f63472474d`**, **46** items, rc 5 (one SHORT cell: `both:multi_doc` 0 of 4 — the registered outcome). ⚠ SUPERSEDES the first build's `b8c9e64b…` / 47 items, withdrawn by the Fable pack audit's fold F1 (§10 correction 2) |
| pack version | **`0.1.0-zh-tranche`**, passed explicitly on the build runline. `PACK_VERSION` defaults to `0.1.0-pilot`, which would mislabel this pack |
| pack destination committability | `.gitignore` carries `!eval/real/gold/surge-zh/*.jsonl` beside the `surge/` rule; proven by `git add --dry-run` with and without the line (`eval/reports/session-103/lane-s/probes/19-gitignore-pack-destination.txt`) |
| corpus manifest sha256 | `2902afae722f32ba02cbfbd73b9c293142e06c7af510e046d5e78fa9d91289a5` (`eval/real/corpus/manifest.json`, the promoted RUN manifest) |
| code commit at the draw | base `27913531` (the session-102 records tip); the widening is this lane's `9920094f` and its round-1 fold commit, which the pin tag names |

---

## 2. The cell table — 50 items, `ZH_TRANCHE_CELLS` in `eval/tools/surge/draw.py`

| language | same | other | both | topic_adj | off_topic | total | multi_doc | visual |
|---|---|---|---|---|---|---|---|---|
| `zh` | 30 | 8 | 4 | 6 | 2 | **50** | 6 | **0** |

Rules (all four `check_cells` refusals apply and are executed by the draw and the build):
30 + 8 + 4 + 6 + 2 = 50; `multi_doc 6 ≥ both 4`; `multi_doc 6 + visual 0 ≤ answerable 42`;
`multi_doc − both = 2 ≤ same + other = 38`.

**`visual` is 0 DELIBERATELY, and this is the record of why.** The zh draw population carries
**two** eligible visual seed chunks in total (`VISUAL_SEED_PREDICATE`, both on `kernel-*-zh.pdf`;
`census.corpus_cells` zh rows: html 0, techdoc 2, textbook 0). A visual cell drawn from a population
of two is a coincidence, not a stratum. The en/ru/de/es pack carries `visual` cells; the zh tranche
does not, and no zh reading may be compared with a visual one.

**The table's SIZE is a controller parameter of a report-only instrument** (row-4 plan §2.4
"Decision recorded here"), listed for owner objection as decision 4 of that plan's §6. It mirrors
the pinned table's `de`/`es` row size (50 each) against a 28-document zh population.

---

## 3. The eligible population

`draw.py`'s own predicates, executed, not asserted — `census.json` carries each one:

* documents: `status IN ('active','degraded')` **and** a row in the promoted corpus manifest
  **and** `km.documents.language = 'zh'`. Measured: **28 zh documents** — **26 `active` + 2
  `degraded`** (`vue-essentials-list-zh.pdf`, `vue-essentials-reactivity-fundamentals-zh.pdf`,
  both `CHUNK_STATS`), of the 35 row-1 documents; probe
  `eval/reports/session-103/lane-s/probes/04-zh-supply-census.txt`.
  ⚠ **Correction by citation to the row-4 plan §2.4 (iii)**, which says the draw runs "over the 26
  ACTIVE zh documents … degraded and `und` documents are excluded by the draw's own `active`
  predicate". The predicate is `active` **OR `degraded`**, so the 2 degraded PDFs ARE in the
  population; they contribute **0** eligible text seeds, so the drawn set is unaffected — MEASURED,
  not assumed (`11-degraded-zh-pdf-chunks.txt`): each carries 15 chunks, exactly one of them
  `extract_eligible` with `language = 'zh'` and **297 chars**, under `MIN_SEED_CHARS = 400`; the
  other 14 are `language = 'und'`, refused by the pool builder's language-match rule, and their
  visual chunks carry no `embedding_v`. The two `und` scan halves are out because `und` is not a
  surge language, not because of the status predicate. ⚠ The plan's **"22 html" is RIGHT** and an
  earlier draft of this paragraph was wrong to query it (r1 M4d): 22 html ROWS = 18 zh active + 2 zh
  degraded + 2 `und` degraded, all typed `html` by the manifest; 26 active zh = 18 html + 7 techdoc
  + 1 textbook (`eval/reports/session-103/plan-probes/08-row1-docs-canon.txt`).
* text seeds: `retrievable AND extract_eligible AND NOT graphic_dropped AND kind IN ('text','table')
  AND length(text) BETWEEN 400 AND 4000`, chunk language = document language, **minus** the
  `--full` furniture filter (reference/citation/navbox sections), which this mode also applies.
* `other_language` / `both` evidence is **English**: `other_language_for("zh", …) == "en"`, STATED
  in the code, never reached through the `de`/`es` round-robin (pinned by test). Rationale: the zh
  set's subjects (Vue, ECharts, Dubbo, the kernel docs, the Rust book, the Debian installer) have EN
  siblings in the corpus and no `ru` ones.
* `topic_adjacent` seeds are **zh**: `topic_adjacent_language_for("zh", …) == "zh"`, likewise stated.
* `off_topic` slots carry no seed.

⚠ **The text-seed predicate above is the TEXT POOL's, and the MULTI-DOC arm does not apply it** (r1
M3). `_draw_multi_doc` pairs two documents that share an ENTITY and then takes, from each, a chunk
carrying a claim of that entity: `fetch_entity_chunks` selects on `entity_id`, `doc_id` and
`chunk_id IS NOT NULL` ONLY — **no language, kind, length or eligibility predicate** — intersected
with the document's text index. The consequences are registered in §10 by seed id rather than
designed away: the draw is deterministic at seed 85, it is recorded, and re-drawing to dodge a
known refusal would be fitting the instrument to its own draw. The three expected refusal classes
are named in the authoring rubric's mis-draw list so every shard refuses them the same way:
**twin-pair** (two renderings of one source — same stem, `.txt`/`.pdf` or `.html`/`.pdf`),
**cross-language pair on a shared token** (an entity string that co-occurs without a shared
subject), and **non-eligible chunk** (a chunk the text-seed predicate would not have admitted).

---

## 4. Item and evidence rules — the pinned PREREG §3, with the zh deltas

Inherited **verbatim** from `PREREG-w8-surge.md` §3 rules 1–9 (the item JSON shape, the
sha256 + canonical char range + verbatim quote key, the `multi_doc`/`evidence_strata`/`visual`
semantics, the loader's at-load quote verification, the canary rule, the blind-shard rule, and the
committed-pack rule). Four deltas, and nothing else:

1. **§3 rule 1 — `language`.** Every item of this pack is `language: "zh"` and **the answer is
   expected in Chinese** (charter decision 2), including on the 12 `other_language` and 8 `both`
   seeds whose evidence is English.
2. **§3 rule 5 — `expected_facts`.** 2–5 regexes, each matching `expected_answer` (model-enforced).
   Chinese has no case and no word boundary, so an anchor MUST be a numeral with its unit, an ASCII
   identifier copied from the source, an ISO date/version, or a proper name — never common Han
   prose. A seed that offers none of those sets `facts_report_only: true` with a `note`.
   `facts_report_only` is expected to be commoner here than in the en/ru pack; the rate is a pack
   statistic, **reported, never a bar**.
3. **§3 rule 6 — `frame`.** Every evidence span of this pack is `frame: "canonical"`. There is no
   `visual` cell, so no `frame: "chunk"` row may appear; the builder and the loader both verify each
   quote at its offsets in `/srv/km/derived/canon/<sha>.txt` at BUILD and at LOAD.
4. **§3 rule 9 — the pack is committed** (`eval/real/gold/surge-zh/`), the OI-341 posture and ruling
   4 of D-IMPL-278, exactly as the en/ru pack.

**§8 and §9 of the pinned PREREG, named rather than inherited in silence** (r1 M2):

* **§9 (refusals) is inherited in full** — the `km`-DSN refusal, the `rubric_grader_sha` /
  `rubric_authoring_sha` / `content_hash` pairing refusal and the clone-parity refusal all apply to
  this pack unchanged, and §6 below adds this tranche's own.
* **§8's RE-ANCHORING is inherited in full** (`reanchor.py` is script-agnostic: it works on canonical
  offsets and byte substrings).
* ⚠ **§8's UNANSWERABLE RE-VERIFICATION is NOT APPLICABLE to this pack, and its 8 unanswerable items
  (6 `topic_adjacent` + 2 `off_topic`) are committed UNPROBED.** `probe_unanswerable.py` runs an
  OR-relaxed FTS key-token probe over `REGCONFIGS = ("english", "russian")` with **no `han_bigrams`
  arm** (`eval/tools/surge/probe_unanswerable.py:84`; its own docstring at `:83` still records "the
  surge pack has no zh items"). A zh chunk's `tsv` carries Han as WHOLE punctuation-delimited runs on
  the english leg, so a Han question token matches only an identical run: the probe would return
  `hit_count 0` **by construction** — an UNPROBED item that reads as a cleanly-probed one, which is
  worse than no probe at all because the zero looks like a measurement. A zh question carrying the
  ASCII identifiers this pack's rubric asks for would be PARTIALLY probed, which is worse again.
  **Therefore: the probe is not run on this pack, no `probe_summary` is passed to the build, and no
  `answerable_after_probe` loop exists for these 8 items.** Their unanswerability rests on the
  authoring rubric's own discipline and on the shard's knowledge of its seed — stated here so no
  reading credits them with a safety net they do not have. Adding a Han-bigram arm to the probe is
  W8-6 work with its own test, carried on the OI row drafted in the lane report beside the grader
  enum and the dead `--census` flag.

**Item and seed IDs are PACK-SCOPED.** The draw mints `surge-seed-0001…0078` and the builder will
mint `surge-0001…`; the pinned pack's ids have the same spelling. Nothing joins the two packs and
neither file is ever concatenated with the other — but no reading may cite a bare `surge-0007`
without naming its pack. (The alternative, an id offset, would have to be a code change and a
re-draw; it is recorded here as the known property instead.)

---

## 5. Reading rules — the pinned PREREG §5, inherited

§5.1 (report-only and what that forbids), §5.2 (**"recall" is NEVER cited from this instrument**),
§5.3 (answer language — two readings, labelled, never merged; for this pack the DETECTOR reading is
the one that carries information — `km.ingest.langdetect.predict_top_label` does label `zh` — while
the TEMPLATE reading exists only where the abstain template fired, and `score.py`'s
`false_abstention` gate keys on `method == "template"`, so an unanswerable zh item read by the
detector alone is not a template reading and is never counted as one), §5.4 (`raw_span_failed` per item vs
`raw_span_unverified` run-level) and §5.6 (latency) are inherited verbatim. §5.5 (the `de`
same-language lexical handicap) does not apply — there is no `de` here — but its SHAPE does: a
cross-script `other_language` / `both` item carries a lexical handicap of its own (a Chinese query
against English text shares no tokens with it and reaches the FTS plane only through the Han bigram
arm, which is RETRIEVAL-ONLY and never provenance), so the zh `other_language`/`both` cells are read
BESIDE the `same_language` cell and never pooled with it.

**Its first run (W8-6) is an UNPAIRED FIRST READING.** There is no W8-2 zh baseline — the pinned
pack has no zh items — so no delta, no regression and no comparison with the en/ru pack may be
computed from it. It is a first picture of a cross-script surface, read as such.

---

## 6. Refusals (mechanised, not prose)

1. `check_cells(ZH_TRANCHE_CELLS)` at draw AND at build; a table that does not sum is exit 4.
2. `allocate_slots` REFUSES a slot whose evidence language has no eligible document — never a
   silent substitution (pinned by `test_a_zh_slot_with_no_en_documents_is_a_refusal…`).
3. `assert_no_markers` — a `graphic_dropped` chunk in the draw is exit 2; an empty or
   marker-bearing body is dropped as `empty_text`.
4. Every `frame: "canonical"` quote is byte-verified against the derived canon at build AND at load;
   a mismatch is a build/load FAILURE, never a re-location.
5. `build_pack.py` exit 5 = a SHORT cell; the pack is still written and the shortfall is recorded
   by key. A short cell is reported, never back-filled by relaxing the table.
6. The authoring shards see ONLY their seed shard — no database, no retrieval result, no other
   lane's items.
7. ⚠ **The GRADER is not widened by this lane and this is a refusal, not an omission.**
   `surge.grade_fold.GradeRow.language_confirm` and `grade_local`'s stub enumerate
   `en/ru/de/es/und`; a zh answer has no `language_confirm` value to carry. **This pack may not be
   graded until that enum is widened** (a W8-6 change, with its own test). Building and committing
   the pack is what this lane delivers; grading it is not in it.

---

## 7. What this tranche does NOT do

No run, no grading, no unanswerable probe (§4), no `draw.py --full`, no edit of the pinned PREREG /
grader rubric / 992-item pack, no gate row, no bar, no verdict word. The en/ru/de/es tables are
untouched and the zh table is never unioned with them.

---

## 10. AUTHORING budget — filled from the MEASURED draw

`draw.py --zh-tranche --seed 85 --doc-cap 3 --out-dir eval/silver/surge-zh/draw` on live `km`
(READ ONLY), rc 0 — the runline as recorded, RE-EXECUTED into that directory after round 1 noted
that the first execution had used the brief's `eval/real/gold/surge-zh/draw` and the files were
moved; `seeds.jsonl` is byte-identical across the two runs (`70fe32a0…`, log
`probes/07-draw-run.log`), so the artefact is the same draw,
**78 seeds written, 0 cells short of target, 0 cells short of over-draw**:

| cell | target items | over-draw factor | seeds wanted | seeds drawn | short | refusals |
|---|---|---|---|---|---|---|
| `zh:answerable:same_language:single_doc` | 28 | 1.5 | 42 | **42** | 0 | — |
| `zh:answerable:same_language:multi_doc` | 2 | 2.0 | 4 | **4** | 0 | `no_document_pair_for_the_strata` 895, `no_eligible_chunk_carrying_the_entity` 1 (900 entity candidates scanned) |
| `zh:answerable:other_language:single_doc` | 8 | 1.5 | 12 | **12** | 0 | — |
| `zh:answerable:both:multi_doc` | 4 | 2.0 | 8 | **8** | 0 | `no_document_pair_for_the_strata` 567, `no_eligible_chunk_carrying_the_entity` 1 (576 scanned) |
| `zh:unanswerable:topic_adjacent` | 6 | 1.5 | 9 | **9** | 0 | — |
| `zh:unanswerable:off_topic` | 2 | 1.5 | 3 | **3** | 0 | — |
| **total** | **50** | — | **78** | **78** | **0** | — |

Other measured keys: `documents_eligible_for_the_draw` 662 (whole corpus), zh corpus cells
`html 20 docs / 82 text seeds`, `techdoc 7 / 158`, `textbook 1 / 548`, `visual 2` (techdoc only);
`furniture_filter.chunks_excluded` 1840 (corpus-wide); `entity_limit` 12000, which **covers the
whole measured multi-doc entity universe** — `census.zh_tranche_supply.multi_doc_entities_read`
**11,648**, so the limit truncated nothing and the `both` cell is drawn from every candidate rather
than from an arbitrary lowest-id subset.

**The multi-doc supply keys are in the census** (r1 point 4), derived by `zh_tranche_supply` over
exactly the entity population `_draw_multi_doc` walks, so a short multi-doc cell is read against its
OWN supply: `entities_touching_a_zh_document` **636**, `entities_with_a_zh_AND_an_en_document`
**475** (the `both` cell's supply), `entities_spanning_2_or_more_zh_documents` **107** (the
`same_language:multi_doc` cell's supply). These agree exactly with the independent bounded DB
measurement taken at the plan's round-1 review and with this lane's own probe
`eval/reports/session-103/lane-s/probes/05-zh-multidoc-entities.txt` (which also reads **2,533**
distinct entities with a claim on a zh document, multi-doc or not — a corpus-wide figure, NOT a
supply figure for any cell).
Documents represented in the drawn seeds: **24 zh + 17 en = 41**, max **3** seeds on any one
document (= the cap, never exceeded).

⚠ **The multi-doc cells' REAL margin, by seed id** (r1 M3; audit
`eval/reports/session-103/lane-s/probes/18-multidoc-pair-audit.txt`, every one of the 12 multi-doc
seeds printed with its two documents, chunk languages and kinds). The `2.0x` over-draw above is the
NOMINAL margin; three of the 12 seeds carry a shape the rubric refuses, so the margin the cells
actually have is:

| seed | cell | shape | expected outcome |
|---|---|---|---|
| `surge-seed-0007` | `both:multi_doc` | `echarts-concepts-dataset-zh.html` + a 403-char `chunk_language: und` chunk of `Bitwig_Studio_User_Guide_en_53.pdf`, joined on entity `TIME` | REFUSED `not_genuinely_multi_doc` (a shared token, not a shared subject; and a chunk the text-seed predicate would not have admitted) |
| `surge-seed-0010` | `same_language:multi_doc` | `kernel-submitting-patches-zh.txt` + `kernel-submitting-patches-zh.pdf` | REFUSED `not_genuinely_multi_doc` (TWIN-PAIR: one source rendered twice) |
| `surge-seed-0011` | `same_language:multi_doc` | `kernel-readme-zh.txt` + `kernel-readme-zh.pdf` | REFUSED `not_genuinely_multi_doc` (TWIN-PAIR) |

So `both:multi_doc` has **7 genuine seeds for 4 items** and `same_language:multi_doc` has **2
genuine seeds for 2 items — ZERO margin**.

> ⚠ **MEASURED AFTER AUTHORING — this prediction was WRONG on the `both` cell, and the correction is
> recorded here rather than by rewriting the paragraph above** (the paragraph is what this
> pre-registration believed before the shards ran; this file was not yet pinned, so the amendment is
> made by addition, in the keep-and-correct convention). **Measured: 7 of the 8 `both` seeds were
> refused `not_genuinely_multi_doc` and the cell filled 1 of 4**; `same_language:multi_doc` filled 2
> of 2, exactly as predicted, on seeds 0009 and 0012. The prediction failed because the audit's twin
> test compared full file STEMS, so `debian-install-guide-zh.txt` + `debian-install-guide-en.txt`
> read as a legitimate cross-language pair; the shards, reading the text, saw the same document in
> two languages. **The zh corpus is largely a TRANSLATION of the en corpus, so a shared entity across
> a zh and an en document usually means they ARE the same document** — and the `both` stratum is
> therefore close to structurally unavailable here. The surviving item (`surge-0001`, seed 0006, a
> rust-book zh/en pair) is genuine on the right ground: its two spans carry DIFFERENT facts. Not
> repaired — no re-draw, no hand-fill; the cell stands SHORT at 1 of 4, `build_pack` exited 5, and
> the design item is carried on the lane's OI row (d). Full record:
> `eval/reports/session-103/lane-s/README.md` §4b and `build-record/refusal-census.txt`.
> **⚠⚠ THIS CORRECTION IS ITSELF WRONG BY ONE — see CORRECTION 2 immediately below. Its last
> sentence ("The surviving item … is genuine on the right ground") is STRUCK.**

> ⚠⚠ **CORRECTION 2 — MEASURED AFTER THE PACK AUDIT (Fable pack audit r1, 2026-09-22), a SECOND
> addition; correction 1 above is retained as the record of what was believed and is marked wrong.**
> The one surviving `both` item, `surge-0001` from seed 0006 (rust-book zh/en), is **also a
> translation twin** and is now refused. Executed probe, re-derived in the lane
> (`build-record/audit-major-verify.txt`): the zh canon `fd4f0130…` contains BOTH
> `Method Request-URI HTTP-Version CRLF` (at 665955) **and**
> `HTTP-Version Status-Code Reason-Phrase CRLF` (at 666769) — 814 chars apart in one chapter — and
> the en canon `40837ff8…` likewise. The question is therefore fully answerable from EITHER book,
> which is `not_genuinely_multi_doc` by the rubric's DOCUMENT-level test. The pack's own
> `alternate_doc_sha256` on both spans and `build-report.alternate_scan.items_with_twins` already
> recorded it; correction 1 quoted that key and did not read it against its own "genuine" claim.
> **The shard is NOT at fault and this is a defect in the INSTRUMENT, not in the authoring:** the zh
> seed chunk ends at 666715, **54 chars before** the second fact begins, so a blind shard (rule 8)
> cannot apply a document-level rule from a chunk window. **THE MEASURED READING: the `both` cell is
> 8 of 8 REFUSED, 0 of 4 filled.** The `both` stratum is not "close to" structurally unavailable on
> a translation-parallel corpus — on this corpus it is unavailable. Repair: an AUDIT act, recorded as
> such — seed 0006's authored record was MOVED to its shard's `refusals.jsonl` as
> `not_genuinely_multi_doc` with the note "auditor-found (Fable pack audit r1): translation twin,
> both facts in each book", the withdrawn record kept verbatim at
> `build-record/withdrawn-surge-seed-0006.json`, and the pack REBUILT with the same runline. No
> replacement seed, no hand-fill, no re-draw. `content_hash` moved
> `b8c9e64bc1537cd197e1ca9cce3b417e18cd0e69aae4edaa1fa7c5188f67014b` →
> **`378b9ee79b0baee3cee27843b03afa7c167e9121f7db53cd1aebc2f63472474d`**, 47 → **46** items, rc 5.
> The instrument gap — a chunk-window shard cannot enforce a document-level rule, while the build's
> twin scan CAN and today only reports — is carried on the lane's OI row item (d).

**The registered consequence: that cell may come out
SHORT, the build writes the pack anyway and exits 5, the shortfall is reported by key, and it is
NEVER filled by hand, by re-drawing, or by accepting a twin pair.** The zh population is unusually
twin-rich (`kernel-*-zh.{txt,pdf}`, `vue-essentials-*-zh.{html,pdf}`), which is why this is stated
in advance rather than discovered at build. The **107** `entities_spanning_2_or_more_zh_documents`
supply figure counts candidate pairs, not GENUINE ones — a distinction this paragraph is the record
of.

⚠ **Recorded divergence from the round-1 review's supply arithmetic.** That arithmetic assumed a
flat `ceil(1.5 n)` over-draw (same 45 · other 12 · both 6 · topic 9 · off 3 = 75 seeds). This mode
takes the PREREG §10 **re-shape** instead — 2.0 on `multi_doc` and `visual` cells, 1.5 elsewhere,
the registered response to the pilot's measured 33 % multi-doc refusal — and `allocate_slots` splits
`same_language 30` into 28 `single_doc` + 2 `multi_doc` slots (rule 3 puts the 2 multi_doc items
beyond `both` into `same_language` first). Hence **42 + 4 + 12 + 8 + 9 + 3 = 78**, not 75, with the
extra 3 seeds landing exactly on the two thin `multi_doc` cells. Flat 1.5× would have given the
4-item `both` cell 6 seeds, i.e. zero margin at the measured 33 % refusal rate. The re-shape is
registered here; it is a draw-side parameter of a report-only instrument, not a bar.

**Refusal-rate ASSUMPTION** (the planning input, not a measurement of this tranche): the pinned
PREREG §10's measured pilot rates — overall 11.8 %, by kind `multi_doc` 33 %, `visual` 25 %,
`single_doc` 7 %, `topic_adjacent` 0 %, `off_topic` 0 %. Applied to the drawn seeds that predicts
≈ 39 / 2.7 / 11 / 5.3 / 9 / 3 accepted against targets 28 / 2 / 8 / 4 / 6 / 2 — every cell covered,
the two `multi_doc` cells with the thinnest margin. **The tranche's OWN refusal rate, by reason and
by seed kind, is computed from `refusals.jsonl` at build and reported as the pack statistic**; it is
expected to run HIGHER than 11.8 % (a technical zh corpus with many pure code blocks) and that is a
reading, not a failure.

**MEASURED authoring outcome** (the §10 budget's own read-back, AFTER the pack audit's fold): 4
shards × 20/20/19/19 ran; **61 items authored / 17 refused of 78 = a 21.8 % LANE refusal rate**
against this section's 11.8 % assumption, by kind `multi_doc` **83.3 %** (assumption 33 %),
`single_doc` 13 % (7 %), `topic_adjacent` and `off_topic` 0 % (0 %); by reason
`not_genuinely_multi_doc` **10** (of which 6 TRANSLATION twins, 2 FORMAT twins, 2 BARE-TOKEN joins —
classed by the predicate each name states, not by a stem proxy), `boilerplate` 7. One of the 17 is
the AUDITOR-FOUND refusal of seed 0006 and is marked as such in the census. The pack is
`0.1.0-zh-tranche`, `content_hash`
`378b9ee79b0baee3cee27843b03afa7c167e9121f7db53cd1aebc2f63472474d`, **46 items of the 50 targeted**,
15 surplus, and the BUILDER refused **0** of the authored records (every quote and shape check
passed — the builder's `refusal_rate: 0.0` is that reading, never the lane rate).

**Shard plan:** 78 seeds, **4 shards × 20/20/19/19**, round-robin by draw `rank` (the pilot's
3 × 17 shape at this volume), each shard appending its own `items.jsonl` / `refusals.jsonl`, no
shard committing, ≤ 4 concurrent. Projected from the pilot's ≈ 18 s per accepted item and ≈ 6 k in /
1.5 k out tokens per item: **≈ 78 × 6 k ≈ 470 k authoring tokens, ≈ 6 min per shard, one round.**

---

## 11. No-edit rule, and the pin

Effective at pinning, not before. Once an annotated, pushed tag freezes this file, no rule, refusal,
reading rule, cell or budget may be edited; a correction after pinning is made BY CITATION in the
run record. The controller takes the tag after the pre-execution review and fills the line below.

<!-- PIN PLACEHOLDER — the controller replaces the next line's TBD with the annotated, pushed tag
     (convention: `w8-4-pin-surge-zh`). Deliberately OUTSIDE the first 20 lines and inside a
     comment-adjacent block: no `km-eval` reader is pointed at this file (the surge has its own
     tooling and `km-eval` never sees it), and whoever points one at it must first read that
     reader's regex at HEAD and write the spelling it accepts. -->

`pinned_tag: w8-4-pin-surge-zh` (filled at the pin, 2026-09-22)

---

## 12. Rev-2 amendment BY CITATION (2026-09-27, session 109, lane grader) — the grader rubric is FORKED (OI-455 (b), R-109-17)

One reconciliation that belongs to this pre-registration but corrects the §1 pins table rather
than rewriting it. The cited text stands (§1's grader-rubric row, unchanged above); this section
says what now governs, exactly as `PREREG-oi341.md` §8's amendment form.

**Owner ruling R-109-17** (`eval/reports/session-109/owner-rulings.md`): "FORK a
zh grader rubric for the zh surge pack only; the English rubric stays frozen." §1's own ⚠ flagged
this gap at the pin ("UNCHANGED and UNFORKED"), pointing at §6 item 7 above: "The GRADER is not
widened by this lane and this is a refusal, not an omission … This pack may not be graded until
that enum is widened." **§6 item 7's refusal is DISCHARGED by this amendment**: both halves it
named are now widened — the CODE half since session 106 (`grade_fold.py:47`'s
`LANGUAGE_CONFIRM_VALUES = ("en","ru","de","es","zh","und")`; `grade_local.py`'s stub draws from
the same tuple, `grade_local.py:73`/`:679`), and the PROSE half by this fork
(`rubric-grader-zh.md`'s language-enum spots now list `zh`). §6 item 7's own text stays unedited
(the no-edit rule); this paragraph is the citation that lifts it.

**What changed:**

1. A new file, `eval/packs/surge/rubric-grader-zh.md`, sha256
   **`9f9d70aed07d3711324cb498c3fd53cddcdb2545acbf5c4301bebee89bf68cfe`** — a FORK of
   `eval/packs/surge/rubric-grader.md` (`b84d4f0a…`, byte-identical to before this amendment,
   pinned by `tests/unit/eval_tools/surge/test_zh_tranche.py::TestNothingElseMoved` which covers
   the EN pack's rubric, not this one). Grading rules, output schema, refusal shape and blindness
   rules are IDENTICAL between the two files EXCEPT the `language_confirm` DECISION RULE for
   mixed-script answers (FOLD r1 M4: "identical" alone overstated it) — the fork states "judge the
   DOMINANT script of the prose, not the presence of any Latin token" for answers that legitimately
   mix Chinese prose with ASCII identifiers (`dataset`, `Cargo.toml`), a rule the EN rubric has no
   occasion to state because none of its four languages share that mixed-script shape with a
   third-party token set the way zh answers do. Otherwise identical, and the fork adds `zh` to the
   two language-enum spots (the `language_confirm` prose rule and the field-rules table) plus three
   EXPLANATORY notes tied to this pack (cross-language evidence reads `en`, the pack's unprobed
   unanswerable items, the twin-rich corpus) — the same kind of delta the authoring fork made, at
   far smaller scope because the grading OUTPUT contract does not otherwise vary by pack language.
2. `eval/real/gold/surge-zh/manifest.json`'s `rubric_grader_sha` is repointed from `b84d4f0a…` (the
   EN pack's value, which this pack inherited by copy-paste at build time and never actually
   matched its own intent) to the new fork's `9f9d70ae…`. **`content_hash` is UNCHANGED**
   (`378b9ee7…`, still 46 items) — `content_hash` is computed over `items.jsonl`'s raw bytes only
   (`build_pack.py`, `# content_hash over the items file's raw bytes`) and `rubric_grader_sha` is
   never part of that digest or of `loader.py`'s load-time verification (`loader.py`'s
   `REQUIRED_MANIFEST_KEYS` lists it as a key that "may be null"; only `rubric_authoring_sha` is
   checked against each item's `rubric_sha` at load, `loader.py:195-202`). Editing this ONE field
   is therefore not an edit of the frozen pack's identity — the pin this amendment corrects is a
   metadata POINTER, not the pack's content.
3. `eval/tools/surge/grade_prep.py` gained `resolve_grader_rubric(pack_path)`: given the `--pack`
   items.jsonl, it reads the SIBLING `manifest.json`'s `rubric_grader_sha` and returns the rubric
   FILE whose own sha matches it, from a small in-code registry (`RUBRIC_PATH`, `RUBRIC_ZH_PATH`).
   No sibling manifest, or no `rubric_grader_sha` key, falls back to `RUBRIC_PATH` (the EN default)
   — BYTE-IDENTICAL to the behaviour before this function existed, which is what
   `test_no_manifest_falls_back_to_the_default_en_rubric` and
   `test_the_en_pack_manifest_still_resolves_to_the_unforked_rubric` pin. A manifest pin matching
   NEITHER known file refuses (`UnknownGraderRubricPin`) rather than silently grading under the
   wrong prompt. `build_units()` takes the resolved path as `rubric_path` (default `RUBRIC_PATH`,
   unchanged for every existing caller) and stamps the run registry's `rubric_sha256` from it,
   instead of the module-level `GRADER_RUBRIC_SHA` constant. (FOLD r1 M6: `_known_grader_rubrics()`
   builds its sha->path registry ONCE per process, lazily on first call — a rubric added or edited
   after that first resolution is invisible for the rest of the process. Harmless today, since
   `RUBRIC_PATH`/`RUBRIC_ZH_PATH` are the only two entries and neither changes mid-run; commented at
   the definition site rather than removing the cache, since it is two sha256 reads of small files.)
4. **FOLD (r1 F3) — corrected: the grading RUN CONTRACT DOES need one more fix, made in this
   amendment.** The original text here claimed grade_local.py's default rubric is untouched and
   "nothing about the run contract changes" — TRUE for `grade_local.py` itself, but FALSE for the
   driver: `eval/tools/surge/driver.py`'s `run_grading_leg` stamped the MODULE-LEVEL EN constant
   (`GRADER_RUBRIC_SHA`) into every `raw.jsonl` header regardless of `--pack`, while `grade_prep`'s
   registry (hence `grades.jsonl`'s header and the fold report) now correctly carries the PACK's
   resolved sha. A zh run driven through `driver.py` would therefore stamp the EN sha into
   `raw.jsonl` while every other carrier named the zh fork's — `score.Run.grader_sha()`
   (`score.py:126-146`) reads all three carriers and RAISES `WithinRunGraderDrift` on exactly this
   disagreement, which would refuse every OTHER reader of `run.grader_sha()`
   (`analysis2.py:1526`, `demo_compare.py:258`) for G.10 — the very consumer this fork exists for.
   **Fixed**: `driver.py`'s header-stamp now calls `resolve_grader_rubric(pack_path)` too (falling
   back to the pre-existing constant when `pack_path is None`, unchanged for every leg that names no
   pack file), pinned by `test_the_header_stamps_a_zh_packs_own_rubric_sha_not_the_en_constant`,
   `test_a_pack_path_of_none_still_stamps_the_en_constant` and
   `test_a_zh_run_does_not_raise_within_run_grader_drift_end_to_end` (the last reproduces F3's
   failure mode end to end through `score.Run` and shows it no longer raises).
   **A second, independent gap in the same class was also closed**: nothing previously compared
   `grade_local.py`'s OWN `--rubric` sidecar sha (in its `header.json`) against `grade_prep`'s
   registry sha — an operator who forgot `--rubric eval/packs/surge/rubric-grader-zh.md` on the zh
   shards would grade under the EN prompt while EVERY header (including the now-fixed driver one)
   named the zh sha: a self-consistent run that lies about its instrument. `grade_fold.main` gained
   a `--grader-header` argument (pointing at `grade_local.py`'s `header.json`) that REFUSES (exit 7)
   when its `rubric_sha256` disagrees with the registry's, pinned by
   `test_a_mismatched_grader_header_refuses_and_writes_nothing` (the known-worse case: an EN
   `--rubric` against a zh registry) alongside `test_a_matching_grader_header_folds_normally` and
   `test_no_grader_header_is_a_no_op_refusal_check` (pre-OI-455 runlines against a NON-zh registry,
   which pass no `--grader-header`, are unaffected). **FOLD (r2 N3): the flag is REQUIRED, not merely
   optional, whenever `--registry`'s own `rubric_sha256` is the zh fork's** — `main` refuses (exit 7)
   if `--grader-header` is absent AND the registry is zh-pinned, pinned by
   `test_a_zh_registry_with_no_grader_header_is_refused` alongside the known-worse pair
   `test_a_zh_registry_with_a_matching_grader_header_folds_normally`. (The flag stays optional for a
   NON-zh registry — a runline that never touches this pack is unaffected either way.) The
   operator/driver STILL passes `--rubric eval/packs/surge/rubric-grader-zh.md` explicitly for a zh
   run (or reads it from `grade_prep`'s printed `rubric_path`) — what changed is that forgetting it
   now REFUSES instead of silently grading under the wrong prompt while every header lies about it.
   **G.10 RUNBOOK NOTE (Wave 9)**: the G.10 runline for this pack MUST pass
   `--grader-header <grade_local.py's header.json>` to `grade_fold` — the flag is no longer optional
   for this registry, and the FIVE-ARM thinking probe (`/tokenize` first — R-109-18, the grader REPORT)
   must be re-run against whatever grader serve is up at that time before grading, since a re-serve
   whose chat template reads a different switch would make the stated `{"thinking": true}` inert.

**What did NOT change:** the pinned `PREREG-w8-surge.md`, the en/ru/de/es pack (`items.jsonl` +
`manifest.json`, both `BYTE_PINNED` in `test_zh_tranche.py`), `rubric-grader.md`,
`rubric-authoring.md`, and this pack's `content_hash` / `item_count` / cell table (§1, §2) —
all unchanged by this amendment, verified by the tests it lands with.

Nothing in this amendment is a trust-ladder input, a bar, a strata gate or a comparison across the
change (D-IMPL-278 decision 1 stands): the zh tranche was never graded under the old, unforked
pin (G.10 has not run — R-108-7 moves it to Wave 9), so there is no paired reading to invalidate.
