# PREREG — KQ: the KEYWORD-NEED question set (reads the LLM-keyword leg on its GOAL)

## Rev 2 — **READY TO PIN (lane L-KQ, session 115; Rev 2 = the session-115 fill + the folds of the Fable pre-tag fill checks
## r1, r2 and r3, eval/reports/session-115/reviews/prereg-kq-fill-fable-r{1,2,3}.txt; r3 = PIN WITH NITS, its NITs and the D-KQ-18
## disposition folded in THIS commit). The controller creates the annotated, pushed tag below on MAIN's MERGE commit of
## s115/kq, after the merge gate and BEFORE any KQ fold output is read or any alignment map is built; until the tag exists
## `km.evalx.runner.verify_prereg_pin` refuses this file (the tag must resolve).**

pinned_tag: s115-pin-kq-prereg

> Owner ruling R-114-4 (eval/reports/session-114/owner-rulings.txt, verbatim there): "you understand the goal of the new
> keyword search approach, either design an evaluation that accurately assesses the value of the approach in a way that is
> less reflective of our poor corpus choices ...". This file pre-registers that evaluation. Priority classes R-114-5 /
> R-114-6 (lane rule 26). Trust label **`fable-silver-real`**; nothing here is a gate, a verdict or a `km.strata_gates` row
> (D-IMPL-278 decision 1). Plan: eval/reports/session-114/lanes/kq/PLAN.txt; every figure below is quoted BY KEY from a
> committed probe output under eval/reports/session-114/lanes/kq/probes/.

## 1. What is measured

The leg (`[retrieval.redesign] keyword_mode = "llm_terms"`, `keyword_llm_top_k = 5`, live since R-114-4; since R-114-7 it
TRANSLATES its keywords into the retrieval first-class set — `keyword_llm_translate = true`, `keyword_languages =
["en","ru","zh","es"]` — so the SHIPPED arm is LLMKX@5) exists to catch a
passage that hinges on an EXACT, RARE term (an identifier, a model / product code, a version, a Latin-letter proper name)
that dense search and today's AND-of-all-words arm miss. This set asks exactly that question and nothing else:

* every question's answer sits in ONE passage of ONE document that has NO translation family and NO same-stem copy, and the
  question NAMES a critical term that occurs in exactly ONE document of the corpus AS THE LEG SEES IT (§2 L1);
* the critical term is SCRIPT-INVARIANT (ASCII: code / version / acronym, or a Latin-letter word inside a Russian / Chinese
  passage — decision D-KQ-4 (b) dropped url and bare numbers): the same string in every language, so the question can be
  checked against a CODE-held term and the ORACLE reference needs no translation. Under R-114-7 the shipped leg also
  translates the OTHER keywords, which may help or bury the critical-term row (the per-question keyword line, §7);
* translation copies cannot inflate anything: seeds are family-free by construction, and the translation-family population
  (§6) is still computed and REQUIRED (the equality is a check, never an assumption — pooled chunks of OTHER documents may
  carry families).

What this set CANNOT say (stated, not hidden): (i) whether the leg HARMS typical questions — that is the en/ru round's
R-LLMK reading (PREREG-oi341x §D, lane L-RD's reader); here the only harm class is a displaced T10 hit; (ii) en -> es
(P1): 1 eligible es seed on today's store (L-TX p08 `seed_pool_by_language.es.eligible_df1_ge3` 1) — the cell is
**UNREADABLE** and recorded as such; (iii) generality beyond this corpus's rare-term population; (iv) needs whose
critical term exists ONLY in the evidence language's script (a Cyrillic / Han name an English question can reach only
through the leg's translation) — not drawn here, because the question check and the ORACLE need a code-held string that is
the same in both languages (a candidate follow-up set, recorded); (v) the leg under the LIVE pool: every KQ arm is PINNED to the
PRE-FLIP `rrf_truncate` pool (§4a) while production now ships `union_quotas` — transfer of this reading to the live pool is a
STATED ASSUMPTION, shared with the en/ru R-LLMK reading, never shown here.

## 2. The population (code-computed; `eval/tools/kq_draw.py`, row KQ-1)

**Document eligibility** (in order, each counted): E1 active/degraded km document with a manifest row, not a deploy marker,
not a scan twin; E2 in NO family of `eval/packs/retrieval-silver/family-map-v1.json` (sha256
`afecf8b15d0f97afb523043c1060c5c1959ba3fba001d3b0146f7fe2583121a2`, L-TX TX-1: content ∪ pair_id ∪ scan_of); E3 no
same-language document sharing its normalised file stem (K6, L-TX MINOR 2); E4 not a seed document of the en/ru round
(s113 `enru/draw/query-index.jsonl`; the two readings of the leg stay document-disjoint — the PK s111 seeds are COUNTED,
not excluded: excluding them empties zh and de, probe p02 run 0); E5 >= 10 LIT tokens in its canon.
**Seed chunk:** text/table, 400-4000 characters, retrievable, extract_eligible, chunk language = document language
(`oi341_subject_draw.fetch_seed_chunks`; every chunk also passes `oi341_subject_draw.refusal_for`, its reasons COUNTED
in the manifest), visited in a content-keyed order (seed 114, sha256), at most 3
seed chunks examined-and-passing per document.
**Critical-term candidates of a chunk:** its tokens of class code / version / acronym (`family_census`'s LIT groups; url and
bare number dropped, D-KQ-4 (b)) or latin_word (a Latin-letter run >= 4 in a ru / zh chunk), ASCII, length >= 3, with CANON document frequency
exactly 1 (every km document's canon on disk), at most 4 per chunk in a deterministic order.
**The LEG-VIEW checks (km READ ONLY; a Latin term's search form is `english` for an en / ru / zh question — probe p01
`term_form_by_question_language`):** L1 the eligible chunks matching `plainto_tsquery('english', term)` lie in exactly
ONE document; L2 **ORACLE at draw time** — the term ALONE through the leg's own statement and guard
(`keyword_llm.run_tiered_guarded`, top 5) puts the SEED CHUNK in its top 5. A candidate failing either is refused by
name. (A canon DF of 1 is NOT a leg DF of 1: the build's draw-manifest `leg_checks_by_language.en.L1_leg_df_gt_1` 245 of
`leg_checks_by_language.en.checked` 1554 checked TERMS — review r1 NIT 6.)
**Strata** (controller decision D-5; one need unit per document, DOCUMENT CAP 1):

| base stratum (evidence) | units | twin question on the SAME unit (other lane) | class |
|---|---|---|---|
| en-ru (ru documents) | 36 | ru-ru on units 0-2 | P1 36 (+ P2 3) |
| en-zh (zh documents) | 12 | zh-zh on units 0-2 | P1 12 (+ P2 3) |
| en-de (de documents) | 6 | — | P2 6 |
| en-en (en documents) | 6 | ru-en on units 0-2, zh-en on units 3-5 | P1 6 (owner ruling R-114-8) (+ P3 6) |

= 60 grading units, 72 questions (P1 54 = en-ru 36 + en-zh 12 + en-en 6; P2 12 = en-de 6 + ru-ru 3 + zh-zh 3; P3 6). Supply today (p02 `per_language.<L>.documents_with_oracle_seed`):
ru 108, zh 12, de 8, en 194 — **zh is exactly 12: en -> zh draws every eligible zh document** (decision D-KQ-3).
**Term class:** (review r1 NIT 3: the twins sit on units 0-2 / 0-5 of their stratum, so they always carry the FIRST
classes of the round-robin — code, version, acronym for en-ru's ru-ru twins; stated, not balanced) each unit carries a
CODE-assigned target class, round-robin over the classes its stratum's supply carries
(code, version, acronym, latin_word), falling to the next class when one runs dry; the achieved mix is reported
(p06b4 `strata.<s>.class_drawn`; the build's draw-manifest `strata.<s>.class_drawn`), balanced only where supply allows. qids `ret-3001..`, need ids `need-3001..`.
**Determinism:** two executions against one store produce byte-identical outputs (sha256 recorded); the committed
manifest is text-free (ids, sha256, chunk ids, pair, class, counts, the substrate fingerprint); term strings and seed text
are local-only.

**REALISED after authoring (text-free keys under eval/reports/session-114/lanes/kq/authoring/):** check-needs accepted 47 of 60
units (refusals no_askable_term 10, navigation 2, fragment 1); check-questions kept 56 of 56; the pre-registered LENGTH rule
(4-15 words, zh 6-30 characters) then dropped 4 units WHOLE (merge.json `need_units_dropped.question_length` 4: one en-ru
question of 16 words and three zh twins of en-en units — the long codes count as characters). Merged: 49 questions
(merge.json `queries_by_pair` en-ru 31, en-zh 6, en-de 4, en-en 2, ru-ru 3, ru-en 2, zh-zh 1) = P1 39, P2 8, P3 2. Every
stratum is SHORT and is never refilled (§9). One P1 question is EXCLUDED label-free at capture (§5, fill-check MAJOR 1), so
the GOVERNED classes are P1 38, P2 8, P3 2: at P1 38 the leg must be better on 25 if all 38 move (p05 `by_k.38` min_better 25,
min_net 12).

## 3. Authoring — TWO-STEP (PREREG-oi341x §3), with the critical term

* **D-NEED-KQ** (one lane): per unit, the seed chunk + its candidate terms of the unit's class (a numbered list). The record
  = `subject_gloss`, `property_asked`, `answer_type`, `answer_quote` (a verbatim seed substring) and `critical_term_index`
  (an INDEX into the code-computed list — the term string is never retyped, so no LLM reproduction is ever a key, OI-487).
  The need must be one whose question CANNOT be asked without naming the term (the term identifies the subject). A refusal
  with a reason is legal.
* **`kq_authoring.py check-needs`**: the oi341x checks (`answer_quote` verbatim; no 4-word run of the seed in the glosses —
  the critical term's own words exempt) + the index is in range + the ANSWER passage is the seed chunk.
* **D-QUESTION-en / -ru / -zh** (three DIFFERENT lanes; a twin unit's two questions from two lanes): the gloss fields + the
  critical term (inserted by code from the index), never the seed. Instruction: the question must contain the term exactly
  as given (not translated, not paraphrased).
* **`kq_authoring.py check-questions`** (model-free, source-verbatim, legal under OI-487 — it compares a question to a
  CODE-held source string, never two LLM outputs): the term's `english` lexeme phrase (`keyword_llm.term_structure`) occurs
  in the question's `to_tsvector('english', …)` at the same relative positions; the NFKC-casefold substring test is printed
  beside it. A question failing it drops its WHOLE unit (both twins); the drop count is reported by class. Length rules as
  oi341x (4-15 words, zh 6-30 characters). `merge` = `oi341x_authoring.merge`.

## 4. Arms (ONE frozen capture, `eval/tools/rp_capture.py capture`, every arm on T10's config: `rrf_truncate` + the image cap)

| arm | what | role |
|---|---|---|
| T10 | the PRE-FLIP keyword slot (today's AND arm, the capture's own `fts_arm`; L-RD's explicit `keyword_mode = "today"` arm override) | BASE |
| LLMKX@5 | the SHIPPED leg (R-114-7): the frozen keywords (shipped prompt keywords-v2) + their frozen translations (keywords-translate-v1) into en/ru/zh/es as the same concept, one draw per question, temperature 0 | TREATMENT |
| ORACLE@5 | the unit's critical term ALONE through the same statement (plugin `rp_arms_kq.py`) | the perfect-term REFERENCE (§7 (c)) |
| KWRandX@5 | 3 seeded random content tokens of the question + their translations, same statement (L-EN's `rp_arms_en.py`) | CONTROL: TERM CHOICE (G2) |
| KNear@5 | T10's own fused ranks 76-80 | CONTROL: DEPTH (G2, G4) |
| LLMK@5 | the untranslated keywords (the pre-R-114-7 leg) | REPORT-ONLY |
| KWRand@5 | the untranslated random words | REPORT-ONLY |
| KFLAT@5 | the LLMK terms, flat `ts_rank_cd` order | REPORT-ONLY (§8 row KFLAT) |

Every capture reranks only these eight arms (T10 included) (`--arms`); the rerank identity and tau are recorded per arm (0.50 Qwen3).

### 4a. The capture's substrate — statement and pool, PINNED (session 115 fill; SESSION-PLAN §4 NIT 3; controller D-KQ-15)

- **Keyword statement.** The capture runs AFTER lane L-KP's stored keyword index deployed (main `513e8b58a`, migration 0051
  `km.chunk_kw_tv` live on `km`; controller decision D-KQ-15 on the lane's row-0 probe,
  `eval/reports/session-115/lanes/kq/row0/`). The LLMKX / KWRandX / ORACLE statements are therefore the STORED statement,
  marker `stages.keyword_llm.statement = "stored-kw-tv-v1"` (`keyword_llm.STATEMENT_STORED`); the leg-level record of
  `rp_arms_kq.py` carries each leg's `statement` per question, and the reader (`kq_reader.py`, row KQ-4, owed) PRINTS the per-arm count of legs by marker
  (`stored-kw-tv-v1` / `recompute` / fell-open) beside every reading. By L-KP's equality proof the stored statement returns
  the same rows as the recompute statement row 0 timed; what changes is COST, hence fall-opens: on the recompute statement
  row 0 recorded LLMKX fell open on 0 of 49 and KWRandX on 10 of 49 (`row0-summary.json` `by_arm.<arm>.fell_open`).
  Fall-opens in the capture are counted by the RECORDED flag, never inferred.
- **Pool.** R-LLMK's base "the shipped `rrf_truncate` pool" is the **PRE-FLIP pool**: every KQ arm PINS `pool_mode =
  "rrf_truncate"` in its redesign dict (ORACLE@5 in `rp_arms_kq.py`; T10 / LLMKX@5 / KWRandX@5 / KNear@5 / LLMK@5 /
  KWRand@5 / KFLAT@5 by lane L-PF's pins, s115/pf — the capture REQUIRES L-PF merged, since those pins live there; its register_arm then refuses any
  unpinned arm), so a later production flip of `[retrieval.redesign] pool_mode` to
  `union_quotas` (R-POOL) moves no KQ arm. The capture report records the SHIPPED pool mode at capture time beside the pins (keys
  `shipped_pool_mode`, `km_toml_sha256`). REALISED (session 115, eval/reports/session-115/lanes/kq/capture/): `shipped_pool_mode`
  "union_quotas" (production flipped, dd3e29a47) while every KQ arm ran on its pinned `rrf_truncate`; every ORACLE / LLMKX /
  KWRandX leg ran `stored-kw-tv-v1` on 49 of 49 questions, 0 fell open (`leg-statement-census.json`); the ARM-level fall-open
  flags G2 reads (`keyword_llm_fallback:<kind>:<failure>` on the capture rows) number 0 too (capture-report.json `flagged` {},
  leg-statement-census.json `capture_flags_total` 0).
- **Independence from labels.** This fill reads no fold output and no label; it was written before any KQ pool was priced.

## 5. Pool and labels (PREREG-oi341x §B and §C.5 mechanics, unchanged)

Design B (review r1 NIT 2: the price ESTIMATE is understated by construction — it prices six of the eight arms from a pilot
of ordinary questions; the pre-registered STOP at 2,000 records is the guard, never the estimate): per grading unit, the union of every READ selection (the head12 of the eight arms at the capture's tau; a twin
unit = both questions' unions); cap **2,000 records** (priced before any label: `kq_price`; p03 proxy
`union_head12_tau050.mean` 8.5, `max` 14 on the s113 pilot for six of the eight arms). Joined READ ONLY through
`oi341x_topup.py build`; shards / canaries / survivors / pool defects / the blind re-grade exactly as PREREG-oi341x §B
(scratch minted by `oi341x_labelkit.py`, 12 canaries per shard); pass-1 rubric `rubric-pass1-oi341x.md` sha256
`e2a964d10adebb4d416ec261a0fca9a2c21709322abb0df708053689f2176f12` unchanged; fold `--keep-off-pair --need-groups`;
relevant = grade >= 2. A SELECTED chunk that is not pooled reads UNREADABLE (never an EMPTY selection — below).

**EXCLUDED, label-free (fill-check MAJOR 1):** **`ret-3007`** (pair en-ru, class **P1**) — NO arm's head12 selected any chunk
(every arm's reranked scores fell below tau), so its grading unit priced 0 records and has NO pool row (kit/price.json
`records_per_unit_min` 0; kit/pool-build-counts.json `rows_written` 42 for 43 units; reader/label-free-lines.json
`empty_selection_qids`, computed from the capture alone). Such a question cannot be judged and cannot move any contrast; it is
EXCLUDED from EVERY contrast, named in the reading with its reason (`kq_reader.EXCLUDE_EMPTY_SELECTION`), and the governed
classes are **P1 38, P2 8, P3 2** (48 questions — the fold's pack holds the same 48 by construction, never read to derive it).
Every n / mdn in §7-§8 is re-derived at P1 38. Any OTHER question absent from the pack REFUSES (§9).

**Shard parameters, RECORDED (session 115 fill; controller decision D-KQ-16 (a), before any pass-1 dispatch):** seed **114**
and **4** pass-1 lanes (not PREREG-oi341x §B's seed 112 / 113 and 8 lanes — 177 pool records, ~44 per lane); pass 2: the
same seed and 4 lanes, 12 canaries per shard (refuse below 6), >= 2 genuine grade-3 survivors per shard, grade-stratified
dealing, and the canary-RESCUE lane 05 with filler 48 (eval/reports/session-115/lanes/kq/kit/runlines.sh `shard2`).
The 40-pair blind RE-GRADE (controller decision D-KQ-17 (a)): `oi341x_labelkit.py regrade`, lane **20** (no pass-1 lane
graded any sampled pair — the tool's refusal), n **40** (kit/regrade-counts.json `n` 40), seed **114**, grade-stratified from the pass-1 output; the original
grades stay orchestrator-side; its records are kept OUT of the fold (runlines.sh `regrade`).

**REALISED LABELLING, frozen BEFORE the tag (session 115; counts only — eval/reports/session-115/lanes/kq/kit/fold-counts.json;
nothing below was read from a label, and no reading has run):**
- (every local-only sha256 below is also listed in eval/reports/session-115/lanes/kq/local-only-sha256-kq3.txt /
  local-only-sha256-fold.txt, fill-check NIT 2)
- Capture `eval/reports/session-115/lanes/kq/capture/local-only/capture.jsonl` sha256 `888177682d3178e1674acf31ee269b4225937c98b7090fdfdcde29bf1070028c` (49 questions, 8 arms).
- Pool `kit/local-only/kq-pool.jsonl` sha256 `1279d0ca3c794065e85edf99afc38bcf4baf5a4ad7e1244fac7da8bb1246b049` (177 pairs, 42 rows).
- Pass 1: 4 lanes, prepass fatal 0. Pass 2: 4 lanes + rescue lane 05, prepass fatal 0; canaries 12 planted and 12 caught in
  every one of the five shards (catch rate 1.0, floor 0.70, `passed` true) — no shard re-dispatched. Pass-2 additions 0 in every
  lane, so NO pass 3. Blind re-grade (lane 20): 40 of 40 re-graded, kept out of the fold, report-only.
- FOLD (`oi341_gold_fold.py --keep-off-pair --need-groups`, version `0.2.0-oi341x-kq`): pack
  `kit/local-only/gold/retrieval/queries.jsonl` sha256 `f74e3f97e77c79fe287e4b081a512f27d31c5eba5597c284b3fd3913177172fa`, 48 pack queries (the
  49th, `ret-3007`, is the label-free EXCLUDED question above: it had nothing to judge), silver records 177, silver sha256 `25e74e927ffbc0dcaab3f60917a75b12aba00596d4ab7c2320bd0aa855f4d2a0`,
  disputed 0, canary_replaced 0.
- The label-free ANCHOR line (§7 report-only) is committed BEFORE the tag: eval/reports/session-115/lanes/kq/anchor/anchor.json.
- COVERAGE, counts only, by CODE from the capture and the POOL ROWS (qid / member_qids / chunk_id only — never a label or
  grade; fill-check r2 MAJOR 1, recommended): head12 selections of the 8 captured arms over the 48 governed qids with a pool
  row: **1482 of 1482**; questions with an unjudged selected chunk **0** (reader/coverage-line.json `line`,
  `questions_with_an_unjudged_selected_chunk`; reader/coverage_line.py). So the `unjudged_selected` refusal class (§9) is
  EMPTY on this pack before the tag — "with a pool row" reads as "judged" because `fr.judged_pairs` marks EVERY pool candidate
  judged and §5 records 177 pool pairs = 177 silver records with disputed 0 (a pooled-but-ungraded candidate would read
  judged-non-relevant; the pre-existing L-RD design, fill-check r3 NIT 4).
- SEEDS ON-PAIR, counts only, by code (reader/seeds-on-pair.json `seed_pooled` / `seed_on_pair` / `by_class`;
  reader/seeds_on_pair.py): governed seeds pooled 48 of 48, on-pair 48 of 48 (P1 38, P2 8, P3 2) — so `no_relevant_unit` on
  on_pair needs a seed graded < 2.
- The KQ-4 reader (`eval/tools/kq_reader.py read`) reads exactly these files and REFUSES any other (the `kq-inputs` block
  below is parsed by CODE; a differing sha256 exits 2):

<!-- kq-inputs -->
capture: "888177682d3178e1674acf31ee269b4225937c98b7090fdfdcde29bf1070028c"
pool: "1279d0ca3c794065e85edf99afc38bcf4baf5a4ad7e1244fac7da8bb1246b049"
pack: "f74e3f97e77c79fe287e4b081a512f27d31c5eba5597c284b3fd3913177172fa"
queries: "90679b83107c912aace3aa94f746d9f5803fbc005ec7811f124353cd2cc168fc"
need_groups: "f5caf4422b137686dd0f13b90d9a63f900aa84059a1bb5387181b284e5959bc3"
<!-- /kq-inputs -->

  (capture = capture/local-only/capture.jsonl; pool = kit/local-only/kq-pool.jsonl; pack = kit/local-only/gold/retrieval/
  queries.jsonl; queries = eval/reports/session-114/lanes/kq/authoring/local-only/queries.jsonl (the capture report's
  `inputs_sha256.queries`); need_groups = eval/reports/session-114/lanes/kq/authoring/need-groups-merged.json.)

## 6. Populations

`all_judged` and `on_pair` (rp_readings) and **`family_collapsed` = REQUIRED** — the per-passage alignment grouping of
lane L-TX (`rp_family.py freeze` + `align-map` over THIS pack; `--alignment-map`); `family_document_bound` REPORT-ONLY.
**The alignment maps (fill-check MINOR 2):** built AFTER the tag and BEFORE the one read, by `rp_family.py align-map` at
ALIGN_COS **0.80** over `eval/packs/retrieval-silver/family-map-v1.1.json`, in BOTH forms — bridged and `--no-bridge` — each
file's sha256 recorded in the reading. The reader reads the set under each map (`--alignment-map`, `--alignment-map-nobridge`)
and combines them by the TWO-MAP rule (`kq_reader.combine_two_maps`, as the en/ru round): a trigger in `on_pair` /
`all_judged` (map-independent) STANDS; a REVERT resting on `family_collapsed` ALONE stands only when BOTH maps carry it on the
same questions, else it reads REVERT-recommended with `revert_pending_alignment_labels` naming those questions (it stands only
after their moved units' alignments are labelled); and, as the en/ru round (fill-check r2 MINOR 1), L-RD's own per-map
`revert_pending_alignment_labels` (a ONE-question family_collapsed-only REVERT) is CARRIED in each map's reading and PENDS the
combined reading even when both maps agree; KEEP-with-evidence only when BOTH maps read it; any disagreement otherwise
reads KEEP-NO-EVIDENCE (an alignment-sensitive reading never supports KEEP).
Translation-family treatment, stated in every output: seeds are family-free (E2) and K6-free (E3); copies of pooled
non-seed units are collapsed by the alignment map; units of one document never merge.

## 7. The rule R-KQ (reader: `eval/tools/kq_reader.py`, row KQ-4; lane L-RD's helpers imported, never re-spelled)

The REVERT triggers ARE lane L-RD's function (`oi341x_fliprules._llmk_reading`'s `revert_triggers`, s114/rd ad08449d0),
called with the KQ qids as its stratum; it parses THIS block with L-RD's own `parse_params` (probe p04 reads this file's
block — executed, not assumed), so the block carries L-RD's keys:

<!-- flip-rule-params -->
net_min_all_judged: 2
net_min_on_pair: 1
lever_class_worse_max: 1
r_sel_n_active_min: 8
r_llmk_base_arm: "T10"
r_llmk_arm_template: "LLMKX@{N}"
r_llmk_known_worse_templates: ["KNear@{N}", "KWRandX@{N}"]
r_llmk_harm_probe_template: "KWRandX@{N}"
r_llmk_grid: [5]
r_llmk_fixed_n: 5
r_llmk_family_collapsed: "required"
priority_classes: {"en-ru": "P1", "en-zh": "P1", "en-de": "P2", "en-en": "P1", "ru-ru": "P2", "zh-zh": "P2", "ru-en": "P3", "zh-en": "P3"}
<!-- /flip-rule-params -->

Of that block R-KQ READS only: `lever_class_worse_max`, `r_llmk_base_arm`, `r_llmk_arm_template` / `r_llmk_fixed_n`
(= LLMKX@5), `r_llmk_family_collapsed`, `priority_classes` (and `_llmk_reading` reads the rest only to build lines R-KQ does
not use: its same-cell / harm-probe / net_min terms are NOT R-KQ terms). The KQ-only keys:

<!-- kq-rule-params -->
kq_stratum_tag: "kq"
kq_oracle_arm: "ORACLE@5"
kq_random_control: "KWRandX@5"
kq_depth_control: "KNear@5"
kq_g4_arms: ["KNear@5"]
kq_report_only_arms: ["LLMK@5", "KWRand@5", "KFLAT@5"]
kq_alpha_one_sided: 0.05
kq_min_non_tied_p1: 10
<!-- /kq-rule-params -->

`kq_min_non_tied_p1` 10 is a pre-registered CONVENTION (not a measured floor, like `r_sel_n_active_min` 8): below 10
non-tied P1 questions G1 reads "not demonstrated" (at k = 5 all-better the exact null is 0.031 — five questions of 48 would
otherwise carry a KEEP on a set with no load-bearing worse-set clause).

Selection: head12 at the capture's tau; field "exact"; the harness hit rule (rp_readings). Governed populations G =
{all_judged, on_pair, family_collapsed}. `mdn(k)` = the smallest net t with P(net >= t | k non-tied, p = 1/2) <= 0.05
(exact sign-flip; p05 `by_k`: k 10 -> 8, 20 -> 10, 30 -> 10, 38 -> 12, 48 -> 14; k <= 4 -> none). The governed set is the 48
non-excluded questions (§5); P1 = 38.
Order of reading (P1 FIRST, R-114-5/6):
1. **REVERT triggers** — lane L-RD's own (the function above), over the KQ stratum: P1 net < 0 in any population of G; P1
   lever-class (LEFT_POOL, NEWCOMER) worse > P1 better; P1+P2 net < 0 (a P2 loss not bought by a higher class). Any ->
   **REVERT-recommended** (read first, never gated by any probe; each trigger line carries n, non-tied, qids and the null).
2. **Readability** — every named arm captured, no unreadable question in a governed contrast (the reader passes the 48
   governed qids — the capture's 49 minus the label-free EXCLUDED `ret-3007`; any other unreadable question REFUSES by qid,
   §9), both alignment maps given.
   **The ORACLE ceiling term:** C = ORACLE@5 vs T10 on P1 (all_judged); if mdn(C.non_tied) is none or C.net < mdn(C.non_tied)
   the set CANNOT register the leg's goal (no headroom, or the reference itself does not move) -> UNREADABLE.
   UNREADABLE with no trigger -> **KEEP-NO-EVIDENCE** (basis listed).
3. **KEEP-with-evidence** iff ALL: (G1) P1 gain — LLMKX@5 vs T10 on P1: non_tied >= `kq_min_non_tied_p1` AND
   net >= mdn(non_tied) in EVERY population of G;
   (G2) term choice — LLMKX@5 vs `kq_random_control` (KWRandX@5) on P1, by the SAME convention as G1 (non_tied >=
   `kq_min_non_tied_p1` AND net >= mdn(non_tied)) in EVERY population of G, read over the P1 questions where NEITHER arm fell
   open, by the RECORDED flag of EITHER arm (D-IMPL-322 D-10, as L-RD's `control_split`: a fell-open KWRandX@5 carries today's
   arm — L-EN F-1: StatementTimeout on 10 of 30 en/ru questions — and would count every LLMKX gain as a term-choice win; a
   fell-open LLMKX@5 carries today's arm on the lever side); the excluded qids are listed PER SIDE; (G2b) depth — LLMKX@5 beats
   `kq_depth_control` (KNear@5) on P1 by net >= 1 in every population of G, printed with its non_tied and the exact null
   P(net >= 1) — a TERM, never a trigger (fill-check NIT 4);
   (G3) P1 harm — lever-class worse <= `lever_class_worse_max`; (G4) discrimination — G1 computed with each of `kq_g4_arms`
   (KNear@5 only) AS the treatment must NOT hold (else the rule is not discriminating -> KEEP-NO-EVIDENCE). The random
   control is NOT a G4 arm: on a keyword-need question the random words contain the critical term on a share of questions
   (computed label-free, §8), so the random arm can legitimately clear G1 by itself — G2 compares the leg WITH it instead.
   An LLMKX@5 fall-open is the shipped behaviour (the leg's own fail-open) and is read as captured, listed.
4. Otherwise **KEEP-NO-EVIDENCE**, every failing term named.
Printed REPORT-ONLY beside it (never a term): the P2 and P3 cells by class (P2 enters only through the P1+P2 trigger; a P3
gain never offsets a P1/P2 loss); LLMK@5 / KWRand@5 / KFLAT@5 contrasts; the label-free ANCHOR reading (seed chunk in
each arm's head12) and the LEG-LEVEL reading (seed chunk in the leg's own top 5 before the reranker, from the plugin records)
— which separate "the leg missed" from "the reranker dropped it"; `family_document_bound`; cost (gateway-ledger latency,
passages per ask — R-113-1, never a bar). REALISED label-free (reader/label-free-lines.json, fill-check NIT 6): ORACLE@5's
head12 holds the seed chunk on P1 38 of 39 (`anchor_seed_in_head12.ORACLE@5.P1` 38) while the ORACLE leg's own top 5 holds it
on 39 of 39 (`leg_seed_in_top5.oracle.P1` 39): the one difference (`reranker_term_oracle.P1` 1) is the RERANKER term — it is
the excluded `ret-3007` (every score below tau) — REPORT-ONLY, never a term of R-KQ.
L-RD's `read_rules` over rows stamped "kq" is NOT a KQ reading (it selects R-LLMK's stratum by the en/ru stamp; p04 records
it reading "no en/ru stratum") — only `kq_reader` reads this set (fill-check NIT 3).
REPORT-ONLY beside the anchor (fill-check r2 NIT 3): **10** of the 48 governed questions have an EMPTY T10 head12 (no T10 passage
at or above tau; reader/coverage-line.json `report_only_t10_head12_empty_governed` 10) — on those, any arm that surfaces a relevant
passage is "better" by construction of the band; printed beside the reading, never a term.
**The per-question KEYWORD LINE (committed, text-free, REPORT-ONLY; review MINOR 2):** for every question, each frozen
keyword (and each of its translations) ALONE through the leg's statement, top 5: does it hold the seed chunk; and the
critical term's own top 5 (ORACLE) beside it; plus the leg's own top 5 (LLMKX, all concepts tiered). Pre-registered
interpretation of a P1 question where LLMKX@5 misses the seed chunk in head12:
  - TERM-CHOICE MISS: no keyword (nor translation) alone surfaces the seed chunk;
  - TIERING BURIAL: some keyword alone surfaces it, but the leg's tiered top 5 does not — rows matching MORE concepts (the
    other keywords and their translations) ranked above the critical-term row;
  - RERANKER DROP: the leg's top 5 holds it but LLMKX@5's head12 does not (below tau or displaced).
A tiering-burial count is a finding about the shipped tiering under translation (R-114-7), never a term of R-KQ.
**No combination rule (owner ruling R-114-10, "Decide after both").** This set's disposition and the en/ru round's R-LLMK
disposition (PREREG-oi341x §D, lane L-RD's reader — including any `revert_pending_alignment_labels` condition it carries)
are each read under their OWN pre-registered rule and BOTH go to the owner, who decides the live leg. Nothing here combines
them; the tag of this file precedes the reading of any KQ label.

## 7a. The reader: OUTPUT CONTRACT, BLIND BUILD, ONE READ, CLASS LOCKSTEP (fill-check MAJOR 2)

(i) **OUTPUT CONTRACT** (`eval/tools/kq_reader.py`, `OUTPUT_KEYS`; pinned by tests/unit/eval_tools/test_kq_reader.py): per map,
`reading` (one of `oi341x_fliprules.DISPOSITIONS`), `basis` (every failing term / trigger / unreadable reason), `revert_triggers`
and `revert_trigger_detail` VERBATIM from L-RD's `_llmk_reading` over the governed qids, `readability`, `excluded`
{qid: reason}, `governed_qids_by_class`, `cells` (G1 / G2 / G2b / G4 / ORACLE ceiling, per population, each with n, better,
worse, net, non_tied, `better_ids`, `worse_ids`, `worse_classes`), the compact G1 / G2 terms (mdn, holds), `g2_excluded_fell_open`
{lever, control}, `g2b` (net, non_tied, null), `g3` {lever_class_worse, max, holds}, `g4_clears_g1_as_treatment`, the ORACLE
ceiling net / readable, `report_only` (P1 / P2 / P3 cells of LLMKX@5 vs T10; LLMK@5 / KWRand@5 / KFLAT@5 vs T10 on P1). The read
output adds: `reading` = the TWO-MAP combination, `readings_by_map`, `legs_by_marker`, the label-free ANCHOR and LEG-LEVEL lines
(`report_only_lines`), `inputs` {file: sha256}, `alignment_maps` (their records), `prereg_pin` and `reader_git_blob_sha1` (git's SHA-1 blob id, not a sha256
of the reader).
(ii) **BLIND BUILD** — before any fold file is opened: the reader and its synthetic fixtures (`eval/tools/kq_reader_fixtures.py`)
are committed with (a) probe p04 RE-POINTED at the reader (eval/reports/session-115/lanes/kq/reader/p04r_reader_shapes.py)
reproducing the committed session-114 p04_reader_shapes.json BYTE-EQUAL for S1..S8, and (b) the reader's FIXTURE OUTPUT over
S1..S12 (reader/fixture-output.json) carrying the reader's and fixtures' git SHA-1 blob ids — S9 (G3: two P1 LEFT_POOL losses beside 30
wins, no trigger, reads KEEP-NO-EVIDENCE), S10 (an empty-selection question: EXCLUDED by qid, the S1 reading kept; without the
exclusion the reader REFUSES), S11 (KWRandX fell open on 20 P1 wins and the leg on 1: excluded per side, reads KEEP-NO-EVIDENCE;
counted, G2 would hold), S12 (fill-check r2 MAJOR 1: S3's P1 REVERT with ONE lever-only SELECTED chunk left unjudged — the reader
REFUSES naming the question and the cause `unjudged_selected`; the pre-fold reader read it KEEP-NO-EVIDENCE with every trigger
silenced), S13 (fill-check r3 NIT 2, the D-KQ-18 recipe: S3 with kq-0001's single judgment stamped OFF-pair — REFUSES, cause
`no_relevant_unit`, on exactly the on_pair cells G1 / G2 / G2b / G4:KNear@5 / trigger:P1). The fold-read runline does not exist
before this fixture output is committed.
(iii) **ONE READ** — after the tag and the two alignment maps: `kq_reader.py read` once; its runline records the reader blob
sha, the tag, the PREREG pin and every input sha256. A later edit of the reader re-runs the fixture output first, and BOTH
readings (before / after the edit) go to the owner, labelled — never a silent re-read.
(iv) **CLASSES** come from L-RD's `_row_classes` over this file's `priority_classes`; a unit test pins `kq_authoring.PRIORITY`
EQUAL to it (lockstep), so the draw's classes and the reader's cannot drift.

## 8. Construct validity per criterion (a)-(d)

| criterion | (a) what moves it | (b) what else moves it | (c) ceiling / floor on real emissions | (d) known-worse it must separate |
|---|---|---|---|---|
| G1 P1 gain | the leg surfacing the answer passage T10 misses | reranker tau (dropping a leg row), dense already finding it (ties), keyword draw variance (one frozen draw), question authoring (term absent -> dropped) | ceiling = C (ORACLE vs T10, computed from the capture by `kq_reader`); floor = -(P1 questions T10 hits); both printed | S1 known-better -> KEEP-with-evidence, S2 null and S6 too-few-moved (k 5 < `kq_min_non_tied_p1`) -> KEEP-NO-EVIDENCE — read by `kq_reader` itself (§7a (ii): p04 re-pointed byte-equal, fixture output S1..S11), params read from THIS file; on real data G4 (each known-worse as the treatment) |
| G2 vs KWRandX@5 (term choice) | the LLM picking the critical term where random words do not | question length (more content tokens -> the random draw includes the term less often); KWRandX or LLMKX fall-open (the recorded flag of EITHER arm — excluded per side, listed; S11); the translations of the other words | LABEL-FREE, before labels, from the REAL frozen KWRand(X) draw: per P1 question "the drawn random tokens include the critical term" (the code-held term's english lexeme phrase within the drawn tokens' lexemes — model-free, OI-487-safe); the share bounds how often the control can match the leg on term choice; committed as a §8 row by `kq_capture` BEFORE any label | S4 (random hits wherever the leg does) -> KEEP-NO-EVIDENCE; S7 (random hits ~50 % of the leg's P1 wins) -> KEEP-with-evidence (p04) |
| G2b vs KNear@5 (depth) / G4 | the leg's rows being the RIGHT rows, not just five more | the fused tail's composition | LABEL-FREE: per P1 question, the seed chunk inside T10's fused ranks 76-80 (the KNear arm list) — the share KNear can reach; committed before labels | G4: KNear@5 as the treatment must not clear G1 (p04 S1-S7) |
| KFLAT (report-only) | the leg's TIERING | the critical term's row may top BOTH orders (then net 0 though the goal is met); a near-copy of the leg, so as a treatment it would pass G1 | printed | not a known-worse of the GOAL: REPORT-ONLY by (b), and never used in G4 |
| G3 / triggers | a displaced T10 hit | reranker order | floor = -(P1 T10 hits) | S3 P1 harm -> REVERT (p04); S9 lever-class harm under the trigger bar -> G3 fails -> KEEP-NO-EVIDENCE (kq_reader fixture) |
| ORACLE ceiling | headroom of the goal | reranker, tau; dense already finding the answer | computed | S5 no headroom -> UNREADABLE -> KEEP-NO-EVIDENCE (p04) |
| keyword line (report-only) | where a miss happens: term choice / tiering burial / reranker | the translations add concepts (more tiers) | per question, label-free | — (interpretation pre-registered in §7, never a term) |

**(c) of G2, REALISED label-free before any label** (eval/reports/session-114/lanes/kq/capture/random-coverage.json
`by_class.P1`): the frozen KWRand draw covers the critical term on 21 of 39 P1 questions (P2 1 of 8, P3 2 of 2); the excluded
`ret-3007` is one of the covered (random-coverage.json `rows`), so over the GOVERNED P1 38 it covers 20 and misses 18. So on
about half the P1 questions the random control carries the critical term too; G2 can only register where it does not
(18 P1 questions at most): at k = 18 non-tied, G2 needs 13 of 18 better (p05 `by_k.18` min_better 13) — G2 is WEAK on this set by
construction (the question is written around the term), and a G2 failure reads KEEP-NO-EVIDENCE, never REVERT.
(c) is computed from the frozen capture by the committed reader BEFORE the reading is quoted; the p04 shapes are synthetic
and show only that the rule CAN separate. Minimum detectable effect, plainly: with k non-tied P1 questions the leg must be
better on about two thirds of the questions it moves once k >= 30 (p05 `by_k.30.share` 0.667, `by_k.38.share` 0.658 —
the governed P1 class is 38 questions), on 9 of 10 at k = 10; a small real effect reads KEEP-NO-EVIDENCE. The en-en
P1 cell (2 questions realised) cannot be helped by translation (the question and the evidence share a language): it reads the untranslated
part of the leg inside P1 and is printed as its own line beside en-ru / en-zh.

## 9. Refusals (code, not prose)

Draw: a seed from a family / K6 / en/ru-round document; a chunk refused by `refusal_for` (reason counted); a candidate
failing L1 or L2; a zh / ru / de stratum short of its
target (reported, never silently refilled from another language). Authoring: an out-of-range term index; a question without
the term phrase (unit dropped whole). Capture: a missing arm input; a rerank root other than the certified reranker. Reader (`kq_reader.py`, exit 2): an unpinned PREREG; an input whose sha256 differs from the `kq-inputs` block; a pair with no
priority class; a missing alignment map (both forms required); a RESIDUAL unreadable question REFUSES BY QID, never a silent
KEEP-NO-EVIDENCE (fill-check r2 MAJOR 1) — (a) a governed question absent from the pack, or (b) a question UNREADABLE in ANY
governed-contrast cell (G1, G2, G2b, G4, the ORACLE ceiling, and the P1 / P2 trigger cells of L-RD's reading) in ANY governed
population: the refusal names each qid with its cause — `cell_refused` (the CELL itself was refused — cross-tau /
cross-identity, no grouping map or a missing arm — carrying that cell's own keys, fill-check r3 NIT 1), `unjudged_selected` (a
chunk in a governed arm's head12 with no judged pool row; label-free, and EMPTY on this pack by the coverage line of §5) or
`no_relevant_unit` (the question has no relevant unit in that population — e.g. no ON-PAIR grade >= 2 unit; label-dependent,
knowable only at the read) — and the cells it would silence. An unreadable ceiling therefore refuses; the ceiling's readability
reason names "no exact-null threshold at non_tied k" or "net < mdn(k)" separately.
DISPOSITION, pre-registered (D-KQ-18): on this pack `no_relevant_unit` can arise in `on_pair` only (the fold drops any query with no grade >= 2 unit, oi341_gold_fold.py 606-613, and §5 records 48 pack queries = the 48 governed; family_collapsed groups the all_judged units); every governed seed is pooled and on-pair (48 of 48, counts by code, §5). If the ONE read REFUSES with cause `no_relevant_unit` only (`unjudged_selected` is EMPTY by §5), the disposition is fixed here: each named question is EXCLUDED from THAT population's contrasts only, named per population in `excluded`, and stays in every population where it has a relevant unit — the unique disposition that neither silences a trigger nor discards all_judged evidence; no cell number moves (rp_readings.compare already omits an unreadable question from n / better / worse / non_tied). The reader is amended to exactly that shape with fixture S13 (S3 with one P1 question's single judgment stamped off-pair: REFUSED before the amendment, the S3 reading with that question excluded from on_pair after it), the fixture output is re-run, the read is re-run ONCE, and the refusal record AND the reading go to the owner together (§7a (iii)). Any other refusal cause is not covered by this disposition.
