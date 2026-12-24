# PREREG — OI-341 Fable-silver RETRIEVAL + TASK pack (real corpus)

## Rev 2 — **PINNED (pending the tag). RUNNABLE.**

pinned_tag: w8-2-pin-oi341-prereg

> **Rev 2 — 2026-09-14 (session 86, W8-2 step 5, lane F; plan
> `docs/plans/wave-8/w8-2-step5-window2-prep-plan.md` §1 rules 4–6).** Every `TBD` in §1 is filled
> from the FROZEN re-pool pack (pool `a427db4b…`, silver `37ca7dab…`); every §6 before-run box is
> closed with its artefact or struck with its dated reason; §7's no-edit rule is **IN FORCE from the
> annotated, PUSHED tag `w8-2-pin-oi341-prereg`** named above — the tag the controller creates on
> the commit carrying this text. The pin is MECHANICAL, not prose: `km-eval run --prereg` refuses
> unless that line sits in the first 20 lines, the tag resolves, the file is tracked, and
> `git diff --quiet <tag> -- <path>` is empty (`src/km/evalx/runner.py`, `PreregPinError`). Until
> the tag exists a `--prereg` run REFUSES — that is the meaning of "pending the tag", and it is the
> intended state, not a defect.
>
> Authoring plan: `docs/plans/session-81/oi341-fable-silver-retrieval-task-plan.md`.
> Owning items: OI-341 (owner ruling 2026-09-11), OI-224, OI-364, OI-369, OI-370, and the four rows
> the pack's own spot-check filed: OI-384 (pair floors), OI-385 (`off_pair_language`), OI-386 (a
> PASS printed on a report-only bar), OI-387 (the task membership denominator).
> Trust label of everything this pack produces: **`fable-silver-real`** — a parity/consistency
> claim, never human truth (D-IMPL-226), and never a release of the OI-52 exemption.
>
> **Rev 1's banner — STRUCK 2026-09-14 by this revision, kept verbatim, never deleted:**
>
> > ~~Rev 1 — **DRAFT. NOT PINNED. NOT RUNNABLE.** (revised after Fable review r1 + four owner
> > rulings)~~
> >
> > ~~**Nothing in this document is pre-registered yet.** A pre-registration binds only once it is
> > frozen by its own no-edit rule (the PREREG-e6-1b precedent: Rev 4.1 became RUNNABLE and FROZEN
> > at commit `698c64ec`, after every before-run item was closed). Until then every bar here is a
> > **proposal** and every number is a placeholder marked `TBD`.~~

---

## 1. What is being measured, and on what

| | |
|---|---|
| substrate | the E-final corpus in `km` (671-document promoted manifest, drained 2026-09-10); live counts from `km status`, never from a document |
| corpus authority | `eval/real/corpus/manifest.json` — `source_type` authority (OI-66 / D-IMPL-89) |
| suites | `km-eval run --suite retrieval` (live, read-only on `km`) and `--suite task` (live, **clone only** — the adapter persists answers) |
| pack identity | **`oi341-retrieval-silver:a427db4bb545:2026-09-14:37ca7dab0ca9`** (pool sha[:12] : fold date : `silver-final` sha[:12]; both prefixes read off the manifests, never retyped) |
| pool sha256 | **`a427db4bb54508037fbc285aa6cb6535e8907bcd5e3f74da782eb33e5b80db69`** — `eval/silver/retrieval-oi341/repool-s86/topup-en-ru/pool/` (107 queries = the 105 re-pool queries + the 2 accepted en-ru top-up rows; seed 86; built on the clone `km_surge` on the FROZEN stack, D-IMPL-282). Substrate fingerprint at freeze: `max(audit_log.id)` 342,435 · documents 671 · `doc_regions` 136 · eligible chunks 21,805. Frozen before labelling; nothing entered it afterwards. Supersedes the S81 pool `4837021f…` (`repool_of`) and the interim 105-query re-pool `f809ff7f…` |
| silver sha256 | **`37ca7dab0ca9fb0f95104a8962ae7f1aa7a18850c590fc27e853f41f05cf202c`** (`eval/silver/retrieval-oi341/repool-s86/silver-final/silver-final.sha256`; 4,165 records) |
| serving pin | the retrieval set as MEASURED on `gpu-host` at `2026-09-13T23:15:15Z` (`eval/reports/session-86/e6-w2/fit-census.md`, read-only census): **`km-generate`** = `Qwen/Qwen3.6-35B-A3B-FP8`, TP **2**, `gpu-memory-utilization 0.4`, `max_model_len 65535`, `max_num_seqs 8`, `kv_cache_dtype fp8`, **`--reasoning-parser qwen3`**, `--speculative-config {"method":"mtp","num_speculative_tokens":4}`, `--override-generation-config {"temperature": 0.0}`, port 8000 · **`km-embed-text-retrieval`** = `BAAI/bge-m3`, TP 1, `max_model_len 8192`, port 8002 · **`km-embed-visual-retrieval`** = `Qwen/Qwen3-VL-Embedding-8B`, TP 1, `max_model_len 16384`, port 8003, served **batch-invariant** (D-IMPL-266; `scripts/embed-invariance-sweep.py`, canary pair bar **0.9999** — a red `sentinel_pair` means the serve LOST invariance, and the bar is never lowered) · **`km-rerank`** = `BAAI/bge-reranker-v2-m3`, TP 1, `max_model_len 8192`, port 8004. Ports 8001/8005–8007 are DOWN, expected in `[system].phase = retrieval`. ⚠ **`km-generate` THINKS BY DEFAULT on this serve** (session 86, plan §1 rule 9 / §8): the reasoning parser is on and `enable_thinking` defaults true, which degraded the ROUTER's classification call on **74 of 992** surge items in run 3 and its repeat (0 in run 2), **and `rerank_translate` on 147 of 147 `query_language == ru` items in run 3** (144/147 in the repeat, 0 in run 2 — `eval/reports/session-86/reviews/router-fix-round1.md` MAJOR-1; `[retrieval].rerank_translate_query = "ru"`, OI-217 lever B, fails open to the untranslated query). The router fix was **RULED** in-session (plan §8; the RULING record is `dd987cc7`, a plan-only commit — **NOT the fix**); the CODE is **`b4b72c47`** (`_classify` sends `chat_template_kwargs {enable_thinking: false}`), Fable-reviewed CLEAN-WITH-FIXES (`router-fix-round1.md`) and **NOT MERGED to `main` at the time of this text** — it sits on the lane branch and is being EXTENDED under a second owner ruling (every `km-generate` call site decides `enable_thinking` per site; **no serving change**). **Every run-2 leg scored against this pack runs on the re-frozen code AFTER that fix merges**, and a leg that does not must say so — a leg on the superseded freeze runs the 74/992 router degradation. **Which serve change voids which reading** (narrowing refusal 10 against §6b, and the two do not conflict): a change to either **embed serve or `km-rerank` voids the POOL** and forces a re-pool (§6b); a change to the **`km-generate` serve voids the GENERATION readings only** (the task legs, the answer-language reading) and is recorded by citation with the serving pin re-recorded per arm. **The pack identity is pool + silver, never the generation serve.** ⚠ `docs/model-mapping.md` line 67 still calls `km-generate` single-GPU `gpu-a (GPU0)`; the census shows TP-2 across both GPUs. The census row governs here (records correction owed on that doc, not taken from this lane) |
| config pin | `km.toml` as read 2026-09-14 (`load_config().toml` — the frame the eval adapter and the pool builder read; ⚠ NOT `effective_config`, which overlays `km.config` for `/ask`): `[retrieval] dense_top_k_text = 100`, `dense_top_k_visual = 50`, `fts_top_k = 100`, `fused_top_k = 50`, `rrf_k = 60`, `arm_weight_dense_text = 1.0`, `arm_weight_dense_visual = 1.0`, `arm_weight_fts = 1.0`, `tau = 0.10`, `rerank_keep_top = 12`, `hnsw_ef_search = 120` (`hnsw_iterative_scan = "strict_order"`); `[system].phase = "retrieval"`; composer stamp **`composer-v4+reasoning`** (`[composer].reasoning = true`, `page_only_regen = true`, `reasoning_max_tokens = 8192`, prompt `prompts/composer/v4.md`). **CODE SHA — two, and they are not the same commit.** `7157eedf` is the D-IMPL-282 freeze: it is the code the POOL was built on and the SILVER labelled on, and it is the **SUPERSEDED** freeze. **The run-2 legs run on the D-IMPL-284 RE-FREEZE sha — run 3′'s, i.e. `7157eedf` + the router fix `b4b72c47` — recorded BY CITATION from each run's own report header, never retyped here** (this document is pinned before that sha exists, and a pinned document may not be edited to add it). A run record that cites `7157eedf` as its code sha is therefore a PRE-fix leg and must be labelled one. The pool's own `config_pin` block in `pool-manifest.json` carries the **ARM-LEVEL subset** of these values — `dense_top_k_text`, `dense_top_k_visual`, `fts_top_k`, `rrf_k`, the three `arm_weight_*`, `hnsw_ef_search` — plus the 5 + 5 negative counts and the per-arm depth 10. It does **NOT** carry `fused_top_k` (50), `tau` (0.10), `rerank_keep_top` (12) or `hnsw_iterative_scan` (`"strict_order"`), correctly: the pool never reranks, so those four are reranker-side and reach only the task legs and any reranked reading — their values above are read from `km.toml` on 2026-09-14, not from the pool manifest |

## 2. The instrument

| | |
|---|---|
| relevance unit | (query, chunk) at chunk granularity; spans in the **canonical** text (`/srv/km/derived/canon/<sha256>.txt`), derived by machine from a verbatim `quote` |
| judgment identity | **TEXT/TABLE chunks — `frame: "canonical"`:** `doc` := the corpus-manifest **`path`** (absolute) of the chunk's document, via `chunks.doc_id → documents.sha256 → manifest.files[].sha256`; offsets := `chunks.char_start` + the quote's offset in the chunk text; `quote` carried in a NEW OPTIONAL `RelevanceJudgment.quote` field. Pinned in the plan §2.1.1 — a relative name or a sha here reproduces §G.10.<br>**VISUAL chunks (`kind = 'visual'`) — `frame: "chunk"` (controller ruling, session 81, r1 M1):** a visual chunk's `chunks.text` is the VLM TRANSCRIPTION, which does not occur in canonical text at all — canon carries the `[[FIGURE …]]` placeholder. MEASURED on the committed draw: all 110 text/table seeds satisfy `canon[char_start:char_end] == chunks.text`; all 12 visual seeds do NOT, and the transcription is nowhere in the canon file. Such a judgment is therefore identified by **`chunk_id` + `sha256(chunks.text)` at pool-freeze time**, carries `frame: "chunk"`, `chunk_id`, `chunk_text_sha256`, `chunk_kind: "visual"`, and is verified by **RE-READING the chunk**, never by canonical offsets; its recorded span is the chunk's own `[char_start, char_end)` so the scorer's overlap rule still matches. The loader accepts `frame: "chunk"` **only** for `chunk_kind == "visual"` — a text/table chunk HAS a canonical identity and must use it. Drift in the chunk text is a LOUD per-judgment failure, exactly as canon drift is for the canonical frame |
| gold frame | `gold_frame: "canonical"` in the pack manifest, honoured in BOTH the loader (`goldset._validate_retrieval`) and the adapter (`map_gold`) — verify-at-offsets, never source-file re-location |
| grades | 3 = contains the answer · 2 = material part / direct support · 1 = same topic · 0 = irrelevant. **Relevant = grade ≥ 2** (`km.evalx.scoring.retrieval`) |
| retrieval metric | pooled `recall_at_k`, macro per `pair`, then macro over queries for the suite; **`k = 10`** (`[eval].recall_k`, `km.toml:1640`) |
| task metrics | `fact_score` (regex coverage of `expected_facts`), `provenance_score` (set coverage of `required_citation_docs` over citations whose canonical span resolves to a **raw** span — NFR-5), `tension_score` (**structurally 0 — report-only**, tensions are admin-visibility) |
| membership metrics | `gold_located_fraction` (retrieval, already computed by the adapter's mapping report) and `task_membership_fraction` (**new**) |
| candidate pool | **PER-ARM TOP-10** (controller ruling, session 81, r1 M7): dense_text 10 ∪ dense_visual 10 ∪ FTS-AND 10 ∪ **FTS-OR-relaxed** 10 ∪ **fused-A top-10** ∪ **fused-B top-10** ∪ subject seed ∪ 5 same-doc random negatives ∪ 5 corpus-wide random negatives; deduped; seeded shuffle before presentation. ⚠ Depth is a **TRUNCATION**: each arm is retrieved at the stack's own `top_k` under the run's `ef_search` and the first 10 rows are kept — retrieving at `LIMIT 10` under HNSW post-filtering is NOT the same list. **TWO fused sources, not one**: rule 6 scores the A/B on fused-before-rerank recall@10 with arm B substituted into the arms dict, so a pool carrying only fused-A's top-10 would be blind to fused-B's and would bias the verdict against arm B by construction. `rrf_fuse` is imported, with the run's own `rrf_k` / `arm_weight_*`. Every per-arm truncation is recorded in the pool manifest beside the config pin. MEASURED pool size at this depth: **39–42 per query** (12-query smoke, 2026-09-11); the 30–45 figure is EXPECTED, not required |
| **pool** eligibility | `km.retrieval.hybrid._ELIGIBLE` **imported verbatim** (`c.retrievable AND d.status IN ('active','degraded')`) **+ `NOT c.graphic_dropped`**. **No `kind` filter, no `extract_eligible` filter** — `kind = 'visual'` chunks are the only rows carrying `embedding_v`, and the D-IMPL-269 figure-recovery chunks are `extract_eligible = false`; filtering either out would discard ungraded exactly what the arms return |
| **subject-draw** eligibility | text/table seeds: pool predicate + `c.extract_eligible AND c.kind IN ('text','table') AND length(c.text) BETWEEN 400 AND 4000`. Visual seeds: pool predicate + `c.kind = 'visual' AND c.embedding_v IS NOT NULL`. ⚠ the column is **`kind`** (`migrations/0001:104`) — there is no `chunk_kind` column |
| seed language authority | `km.chunks.language` of the seed, required ∈ {en, ru} and equal to `km.documents.language`; otherwise the seed is refused (`language_mismatch`) |
| labelling shape | pass-1 → machine prepass (verbatim assertion, id mint, ~12 canaries/shard) → blind pass-2 (+additions) → blind pass-3 (additions) → fold |
| fold rule | a pass-1 label survives iff pass-2 = `OK`; an addition enters iff pass-3 = `OK`; everything else → `excluded-disputed.jsonl`, counted |
| lane acceptance | canary catch rate ≥ **0.70** per pass-2 lane; a lane below it is discarded and re-run |
| canary identity | A canary **REPLACES** the pass-1 record it was derived from and **KEEPS that record's id**. That — not the mint — is what makes canaries unseparable: every id in a pass-2 shard is `mint_label_id(qid, chunk_id, salt=nonce)` for real labels and canaries alike, so no id-level computation separates anything (with the nonce in hand a recompute attack flags 0 of N records; without it, N of N — both readings carry zero information). ⚠ **The per-shard nonce is a NAMESPACE with defence in depth, NOT a cryptographic seal**: it is `secrets.token_hex(16)` recorded only in the canary registry, and keeping that registry away from labelling lanes is an ORCHESTRATION rule, not a guarantee the code can make. (An earlier revision derived the nonce from the committed seed and called it "sealed"; the review recomputed every lane's value from the worktree — the claim was false and is withdrawn.) Keeping the source's id is also what keeps the ACCOUNTING honest: the pass-2 verdict lands on the record the lane actually judged, instead of leaving the replaced source as a phantom `MISSING` dispute |
| cache busting | `extra_body={"cache": {"no-cache": True}}` on **every** gateway call (OI-57) |
| pool freeze record | every `pool-manifest.json` carries the substrate fingerprint at freeze (`max(audit_log.id)`, documents, `doc_regions`, eligible chunks), the serve pin (`[system].phase`, both embed aliases) and the config source — plan §11.3's "assert at freeze and re-assert at run; a diff voids the reading" |
| gate rows written | **NONE.** `--no-write-gates`; nothing is written to `km.strata_gates` (argued in the plan §9) |

## 3. Pre-registered scoring rules

1. **Relevance** is grade ≥ 2. A judgment enters scoring only if its `quote` verifies at its
   recorded canonical offsets at run time (`gold_frame: "canonical"`); a judgment that fails
   verification is DROPPED and counted in `gold_mapping_failures` — never silently re-located.
2. **Pooled recall@k** per query = |relevant judgments hit within the first `k` fused candidates| /
   |relevant judgments for that query|. Queries with zero relevant judgments are excluded from the
   averages and counted in `zero_relevant_queries` (the existing scorer's rule, unchanged).
3. **The pool is the denominator's universe.** Every recall figure is reported as *pooled* recall
   with its pool depth and the unique-contribution table beside it. A recall number from this pack
   is never compared to one from another pack.

   **The pooling-bias statement that accompanies the depth-10 ruling (verbatim; written into every
   `pool-manifest.json` as `pooling_bias` so no reading can be quoted without it):**

   > The pool is the union of each arm's top-10, the two fused top-10s (arm A and arm B), the
   > subject seed and 5 random negatives. Pooled recall@10 is therefore measured against a
   > denominator that is, by construction, "relevant chunks some arm or fusion ranked in its first
   > 10" — a relevant chunk at any arm rank 11–100 is invisible and can never count as a miss.
   > Compared with the 100/50/100 pool, this biases every recall number further UPWARD, collapses
   > the unique-contribution table into a statement about top-10s only (it can no longer show pool
   > thinness), makes recall@10 close to an arm-vs-arm agreement statistic rather than a coverage
   > estimate, and leaves 5 negatives per query as the only calibration of grader drift. It is a
   > re-pre-registration of the pool depth (plan §2.4, §10 fallback), recorded before any shard is
   > cut; no number from this pool is comparable to one from a deeper pool, and no future arm can be
   > scored on it without re-pooling.
4. **`required_citation_docs`** contains a document only if the fact is not obtainable elsewhere in
   the corpus (deterministic OR-relaxed FTS necessity probe). Questions failing that test are either
   rewritten to name the source or carried with `required_citation_docs = []` and marked
   report-only; both counts go in the pack manifest.
5. **`required_tensions` is empty**; `tension_score` is report-only.
5b. **An ADDITION SUPERSEDES the pass-1 record it upgrades — but ONLY once pass 3 says `OK`.**
   A pass-2 addition names the same `(qid, chunk_id)` as the grade-0/1 pass-1 record it raises, so
   after id translation the two share a `label_id`. When the addition ENTERS (pass-3 `OK`), it is
   the record that enters the gold and the superseded pass-1 record is **DROPPED from
   `silver-final.jsonl` and written to `superseded.jsonl`** with `superseded_by_addition: true`.
   ⚠ Supersession is keyed on the additions that ENTERED, never on the additions SENT: an addition
   pass 3 REJECTS — or never audits — leaves its pass-1 record standing on its own pass-2 verdict,
   and the addition lands in `excluded-disputed.jsonl`. (Keying on presence let a pass-2 lane
   silently delete a correct grade-3 label that pass 2 itself had said `OK` to, with no pass-3 `OK`
   anywhere: measured on 12 rejected/unaudited additions, 12 pass-1 records vanished from the gold,
   the silver AND the disputes while `additions_entered` read 0.)
   An addition is REFUSED — disputed and counted under `additions_refused`, never silently applied —
   when its translated `label_id` is not `mint_label_id(qid, chunk_id)`
   (`addition_label_id_mismatch`), when the pass-1 record it names is already grade ≥ 2
   (`addition_would_regrade` — "pass 2 may only drop, never re-grade" was otherwise bypassable
   through the additions door), or when it repeats a `(qid, chunk_id)` already added
   (`duplicate_addition`, first wins).
   ⚠ The addition records carry the SALTED pass-2 `label_id` (the rubric has the lane copy it
   verbatim) and are translated on the SAME map as the pass-3 verdicts — translating only the
   verdicts filed every addition as a `MISSING` dispute and put none of them in the silver.
   **Label conservation, pinned by test:**
   `pass1 − canary_replaced + additions_entered == judgments + not_relevant + drops + superseded +
   disputes_from_pass1` (with no disputes and no drops this reads
   `judgments + not_relevant + superseded == pass1 − planted + additions_entered`). Nothing
   vanishes: every record is a judgment, a not-relevant silver row, a drop, a dispute or a
   superseded row.

6. **Fused recall** — wherever a comparison rule says "recall" (the OI-364 A/B), it means
   **fused-before-rerank recall@10**: recall over the ranking produced by `km.retrieval.fuse.rrf_fuse`
   (imported, deterministic) with the candidate list under test substituted into the arms dict, at the
   run's own `k` and `weights`. Arm-level recall never carries a verdict — an arm's effect reaches
   retrieval only through fusion, and the two can move in opposite directions. **Reranked recall is
   out of scope** (it needs `km-rerank` over a different pool, i.e. a second live leg).
7. **Arm B's tsquery transformation is PINNED** as the committed, unit-tested pure function
   `eval/tools/oi341_fts_ab.py::relax_tsquery(and_form) -> (relaxed, n_negations_stripped)` over the
   AND-form's **text**: **(a)** remove every negated operand — `!'lexeme'` with any trailing
   `<->`/`<N>` continuation, and the parenthesised `!( 'a' <-> 'b' )` form; **(b)** tidy the `&` left
   dangling; **(c)** replace the remaining `&` with `|`. Phrase operators `<->` / `<N>` are never
   touched. Applied in the `english`, `russian` and (when `query_carries_han`) `simple` Han-bigram
   legs; everything else is byte-identical to arm A (same `_ELIGIBLE`, same `ts_rank_cd`, same
   `LIMIT`).
   ⚠ **A bare `replace(…, '&', '|')` is REFUSED** (re-review B-N1): it leaves `… | !'war' | …`, and
   a negated operand under OR matches every chunk lacking the word — the whole corpus — which would
   flood the pool and hand arm B a fake zero-candidate advantage. **Stripping, not excluding the
   query**, because the pool must be uniform across the query set (an excluded class would carry a
   structurally different pooled-recall denominator and go unmeasured); the cost is that arm B stops
   honouring the exclusion, which is a PRECISION loss visible in precision@10 and attributed by the
   per-query `n_negations_stripped`, reported in the run record.
   A query whose AND-form is a bare negation relaxes to the EMPTY tsquery and is excluded at
   **question-authoring** time, not at A/B time.
   Demonstrated **before the pool is frozen** on OI-364's four probe queries **plus at least one
   negated query and one negated-phrase query**, because the pool contains arm B's output.
8. **Answer language** (R-21) is measured on the EMITTED text by
   `km.ingest.langdetect.predict_top_label` after the pre-clean declared in the plan §4, and is
   reported beside — never merged with — the router's `query_language` and `answers.answer_language`.
   **[→ §8 amendment 1: `predict_top_label` is the reported WITNESS; the GATE is
   `tier2.language_policy_count`, script-level and model-free.]**
9. **Every measurement is paired where a comparison exists** (arm A vs arm B; before vs after
   floor): the same queries, the same frozen pack, one variable.
10. **No threshold is re-pinned from this run.** `[gates].retrieval_recall_min`,
   `retrieval_recall_suite_min`, `task_fact_score_min`, `task_provenance_min` keep their values;
   any re-pin is a second-run act with its own construct-validity sitting.

## 4. Construct validity (a)–(d), per bar

### Bar 1 — `retrieval_gold_membership_min` on `gold_located_fraction` — **GATED**

⚠ **Two instruments, not one** (review r1 m11). The **pre-flight** (R5, `km.evalx.membership`) asks
*manifest membership*: are the gold's anchor `doc` strings present in `[intake].manifest_path`? It
refuses EARLY, before the adapter, and it is **not** this bar. **This bar** is the adapter's
`gold_located_fraction`: the fraction of judgments VERIFIED at their recorded canonical offsets.
Manifest membership ≠ ingested — the 21 quarantined documents are in the manifest, and the 2
`eml_attachment_children` are not.

* **(a)** Whether the gold's anchor documents are in the corpus under test, and whether their
  recorded spans still verify against canon.
* **(b)** Canon regeneration (a re-ingest that changes canonical text). Two movers the older
  `locate_span` path had are CLOSED here: `AmbiguousSpanError` (a quote occurring twice in canon)
  does not apply under verify-at-offsets, and the derived-root mover — `discover_derived_root`
  prefers the newest `/tmp/pytest-of-ai/*/km-e2e*/derived` over `[paths].derived` — is closed by
  pinning `KM_EVAL_DERIVED_ROOT` in the runline. Not the model, not the pool, not `k`, not serving.
* **(c)** Floor 0, ceiling 1, computed exactly by committed functions
  (`km.evalx.membership.membership_report` for the pre-flight; the adapter's mapping report for the
  bar). The §G.10 demonstration in numbers: **35 anchor documents, 0 present** (manifest membership
  0.0) and **189 judgments, 0 located** (`gold_located_fraction` 0.0) — two different denominators
  for two different instruments, never quoted interchangeably.
* **(d)** Separates a mismatched pack (0.0) from a matched one (1.0) perfectly — the strongest
  separation any bar in this project has.
* Proposed floor: **0.95** — the floor every run reads by HARNESS DEFAULT (`km.evalx.runner.DEFAULT_MEMBERSHIP_FLOOR`, `runner.py:494`; the bar renders flagged `"(default floor — not configured in [gates])"` at `runner.py:519`) until the owner runline `scripts/w8-2/w8-2-14-gates-membership-floors.sh` (`3fb5b891`) lands the SAME value in `[gates]`; owner ratification pending (§8 amendment 3). A missing floor does not disable the refusal — green-by-omission is the defect R5/R7 close. Run 1 on the S81 pack read 1.0 (`gold_located_fraction`) and 1.0 (`task_membership_fraction`); the FINAL pack's reading is run 2's.

### Bar 2 — `task_gold_membership_min` on `task_membership_fraction` — **GATED**

As Bar 1 (pre-flight = manifest membership; bar = located), over `required_citation_docs`. ⚠ A
question deliberately carrying
`required_citation_docs = []` (rule 4) must be **excluded from the denominator**, not scored as a
miss. Proposed floor: **0.95** — the floor every run reads by HARNESS DEFAULT (`km.evalx.runner.DEFAULT_MEMBERSHIP_FLOOR`, `runner.py:494`; the bar renders flagged `"(default floor — not configured in [gates])"` at `runner.py:519`) until the owner runline `scripts/w8-2/w8-2-14-gates-membership-floors.sh` (`3fb5b891`) lands the SAME value in `[gates]`; owner ratification pending (§8 amendment 3). A missing floor does not disable the refusal — green-by-omission is the defect R5/R7 close. Run 1 on the S81 pack read 1.0 (`gold_located_fraction`) and 1.0 (`task_membership_fraction`); the FINAL pack's reading is run 2's.

### Bar 3 — pooled `recall_at_k` per `pair` — **REPORT-ONLY on run 1**

* **(a)** The hybrid stack's ability to surface a chunk that answers the query within `k`.
* **(b)** Pool composition and depth; `k`; `rerank_keep_top`; `dense_top_k_*`; the reranker's serve;
  the embedder's serve (and its batch invariance for the visual arm); the FTS arm's AND semantics
  (OI-364 — arm-dependent, and the subject of the A/B in the same leg); the queries' own difficulty,
  which the draw fixes but does not control; the silver's own error rate.
* **(c)** Ceiling: pooled recall is **1.0 by construction** for any query whose only relevant
  judgment is the subject seed and whose seed is retrieved — i.e. the ceiling is an artefact of the
  draw, not of the stack. Floor: 0. **This is the reason the bar cannot be gated on run 1** — the
  ceiling must first be computed from the frozen pool by a committed script and reported per pair.
* **(d)** Unproven. There is no known-better/known-worse retrieval pair on this corpus to test
  separation against; the FTS A/B (§6 of the plan) is the first candidate, and it is itself
  report-only.
* **Therefore report-only**, by the owner's rule for criteria more sensitive to implementation than
  to the measured thing (D-IMPL-246) — the same conclusion PREREG-strata-silver §4 reached.

### Bar 4 — `fact_score` / `provenance_score` — **REPORT-ONLY on run 1**

* **(a)** Whether the shipped answer states the gold facts and cites the necessary documents.
* **(b)** Regex authoring style (a loose regex inflates it; a tight one deflates it); answer length;
  the composer's post-check strip (7 of 31 §G.10 answers shipped with sentences removed — OI-369);
  the 22-citation cap (12 chunks + 10 pages, OI-370), which bounds `provenance_score` mechanically;
  raw-span verification availability (`provenance_verified_fraction`); retrieval itself.
* **(c)** Ceiling: `provenance_score` is capped by the citation cap whenever
  |required documents| approaches it — computable exactly from the pack and the cap, and to be
  reported before the run. `fact_score`'s ceiling is 1.0 only if every expected fact is present in
  some retrievable chunk — assert that at pack-assembly time from the graded relevant set.
* **(d)** Untested on this substrate.

### Bar 5 — answer-language check — **REPORT-ONLY until (c)/(d) are computed**

(c) is computable **today** over the 31 frozen §G.10 answers; (d) needs the mis-languaged control.
Both are before-run items (§6).

### Bar 6 — OI-364 FTS A/B and OI-224 page-ANN — **REPORT-ONLY, no decision rule**

The A/B yields a *recommendation* under the plan's three conditions; the page-ANN yields M1–M3 and
stops. Neither re-pins anything; OI-224's floor extension is an owner decision.

## 5. Refusals (the mechanism, to be enforced by code, not by prose)

Each refusal gets a test before this document is pinned. Draft list:

1. **REFUSE** to score a pack whose pool sha256 does not match the one recorded here.
2. **REFUSE** to score a judgment whose `quote` does not verify at its recorded canonical offsets
   (`frame: "canonical"`), or — for a `frame: "chunk"` judgment — whose chunk's text sha256 has
   drifted since the freeze or no longer contains the quote. Both refusals are per judgment and
   land in `gold_mapping_failures`; neither is ever silently re-located.
3. **REFUSE** any pack containing a `graphic_dropped` chunk (assert on the drawn ids in a second
   read, the §G.6.1 pattern).
4. **REFUSE** to run the task suite — or **any** tool of this leg that can reach `km.retrieval.ask`
   — against a DSN whose database name is `km` (those paths persist an `answers` row and a trace),
   and against any DSN failing the `UTF8 / C.UTF-8 / C.UTF-8` assertion. The A/B and page-ANN tools
   are `READ ONLY` by construction and carry the same refusal.
4b. **REFUSE** to run the task suite against a clone that has not passed the parity assertion of the
   plan §9 step 9 (document/chunk counts with `NOT graphic_dropped`, `max(km.audit_log.id)`,
   `sum(pages.current_rev)`) — the retrieval half runs on `km`, and an unchecked clone silently makes
   the two halves two substrates.
5. **REFUSE** to write any row to `km.strata_gates` from this leg (`--no-write-gates`; a
   `--write-gates` invocation is an error).
6. **REFUSE** to read a suite whose membership metric is below its floor — the run SKIPS the quality
   gates and (proposed, R7) exits 3.
7. **REFUSE** a pass-2 lane whose canary catch rate is below 0.70.
8. **REFUSE** to compare a recall number from this pack with one from a different pool.
9. **REFUSE** to re-pin any `[gates]` threshold from run 1.
10. **REFUSE** to re-run against a changed serve without re-freezing the pack identity.
11. **REFUSE** to write a pass-2 shard that realised fewer than 6 canaries — the 0.70 acquiescence
    floor would have no denominator (`oi341_shards.py --min-canaries`).
12. **REFUSE** to build a frozen pool in which any query resolved no subject seed, or in which a
    dense arm returned fewer than `min(top_k, universe)` candidates (major #8). Both are exit 2.

## 6. Before-run checklist (every item must be CLOSED before Rev 1 can be pinned)

- [x] **the answer-language ceiling computed over the 31 frozen §G.10 answers by a committed script, FOR THE GATING INSTRUMENT** (§4 Bar 5 (c); §8 amendment 1 records the split). Committed script `eval/tools/model_validator/w2_bars_evidence.py`; artefact `eval/reports/session-86/e6-w2/bars-evidence-repool/bars-evidence.md` § `answer_language_violations`. GATE = `model_validator.tier2.language_policy_count` (`dominant_script` vs `script_of_code` through `km.common.lang` — script-level, **no model in the loop**): over the 31 frozen §G.10 answers — an ACCEPTED substrate, so every mismatch on it is a false positive — **comparable 31, non-comparable 0, violations 0 → false-positive rate 0.0000**, and 0 of 31 on the pre-cleaned prose too. **The margin, which "0 of 31" does not show:** the decision rule is a BARE MAJORITY of letter shares (0.5, no threshold), and the smallest dominant-script share on the accepted substrate is `en` **min 1.0000** (`s53-01`, p10 1.0000 / p50 1.0000 — margin 0.5000) and `ru` **min 0.7925** (`s53-30`, p10 0.8542 / p50 0.9966 — margin 0.2925). ⚠ **Blind spot carried into the pin:** on blends of two NAMED frozen answers the known-worse case STOPS being flagged at a donor letter share of 0.6 and a CORRECT Russian answer STARTS being flagged at a Latin donor share of 0.5; no frozen emission exercises either case, and the instrument's own limit (`comparable: false` once a second Latin-script language is activated) stands. WITNESS (fastText `lid.176` `predict_top_label`, a MODEL): 28 measurable / 3 unmeasurable / 0 disagreeing with the seed label (read from `eval/reports/session-81/oi341/answer-language-ceiling-g10.json`, not re-run); **no gate↔witness disagreement**
- [x] **the mis-languaged control demonstrated to fire** (§4 Bar 5 (d)) — same artefact, § `answer_language_violations` (d). **Leg 1, the LABEL SWAP** (the same answers with `query_language` swapped en↔ru): **31 of 31 comparable swapped answers caught → catch rate 1.0000**. ⚠ Recorded with its own weakness: on PURE-SCRIPT text the swap never moves an answer across the 0.5 majority boundary, so 31/31 is caught BY CONSTRUCTION. **Leg 2, the SYNTHETIC MIXED-SCRIPT flips** (constructed from frozen answers, never emitted): an EN answer to a RU query with RU quoted spans (base `s53-10` + donor `s53-26`, claimed `ru`) stops being flagged at donor share **0.6**; a correct RU answer carrying Latin technical text (base `s53-26` + donor `s53-10`, claimed `ru`) starts being flagged at donor share **0.5**. Both flip points are those two rows' and not a distribution. `gateable_candidate: true` is a RECOMMENDATION to the owner (acts 14a/14b), never a pin taken here
- [x] **the pooled-recall ceiling per pair computed from the frozen pool by a committed script** (§4 Bar 3 (c)) — same script and artefact, § `recall_at_k` (c), over pool `a427db4b…` and silver `37ca7dab…`. The ceiling is the SEED-ONLY share: for a query whose only relevant judgment (grade ≥ 2) is its subject seed, pooled recall is 1.0 by construction whenever the seed is retrieved, so that share IS the artefactual part of the ceiling. **en-en 3/27 = 0.1111 · en-ru 7/22 = 0.3182 · ru-en 6/22 = 0.2727 · ru-ru 6/23 = 0.2609 · visual 1/9 = 0.1111 · ALL 23/103 = 0.2233**; 103 of 103 queries carry a relevant judgment. ⚠ **A LOWER bound:** 5 queries whose own subject seed is graded < 2 can never be counted seed-only and sit in the denominator as "not seed-only" by construction. Coverage note carried: 107 silver qids vs 103 queries — 4 silver qids outside the queries file, 0 queries with no silver row; the reading is over the intersection. Bar 3 stays REPORT-ONLY (a generation swap cannot move retrieval recall — it is a TRIPWIRE on §6b's pool-validity rule, `gateable_candidate: false`)
- [x] **the `provenance_score` cap-bound ceiling computed from the pack and the citation cap** (§4 Bar 4 (c)) — same artefact, § `task_provenance_score` (c). **NON-BINDING, and recorded as such:** `required_citation_docs` sizes on the 44 questions are **{0: 22, 1: 22}**, so on the 22 SCORED questions the histogram is {1: 22} and `min(1, 22/|required|)` is **1.0** for every one — the 22-citation cap (12 chunks + 10 pages, OI-370) does not bind on this pack, and a cap-bound ceiling of 1.0 computes nothing. **The real ceiling is the RETRIEVAL-BOUND one, and it is recorded as COMPUTED-WHEN-TRACES-EXIST** — not computed here for want of traces (`--input task_postfix_trace_ids=<jsonl {qid, trace_id}>` plus a `--dsn` naming the clone; the read is index-backed on `retrieval_traces`' primary key, OI-201). Three further bounds below 1.0 are recorded with it: only CHUNK-kind citations reach `cited_docs` (a page-kind citation never credits its document — 256 of the 572 §G.10 citations were page-kind); a cited chunk whose canonical span RESOLVES to False is excluded (NFR-5, an UNVERIFIABLE `None` span still counts); and a document is credited through `documents.meta.intake_relpath` or, absent that, the corpus-manifest sha256 index — on this corpus the sha frame is the only one that resolves. Bar 4 stays REPORT-ONLY (`gateable_candidate: false` — (c) as PREREG-e6-w2 §4.2 names it is vacuous here and (d) needs the task pair)
- [x] **harness riders R1–R7 landed with tests** (session 81, cited by commit): **`cd1a811e`** — R1 / R2 (LOADER half: `goldset._validate_retrieval` stops refusing a real-corpus pack three ways) / R6; **`d796f14c`** — R2 (ADAPTER half, `map_gold`) + the optional `RelevanceJudgment.quote` field + the §2.1.1 judgment-identity / fold → `load_suite` → `map_gold` round-trip pin test; **`55834a0d`** — R3 / R4 / R5 / R7 ("an absence can no longer render as a score", exit 3). Plan and pinning fixes `d01fc02b` / `e21696f7` / `970f4203`; fold-accounting fix rounds `a3853317` / `d07edf80` / `79d95b7e` / `b5599dcc`; merged to `main` at **`a8bd91bb`**
- [x] **R7 exit-code 3 RULED (owner, session 81) and RECORDED** — `km-eval run` exits **3** for a live adapter below the membership floor, `--allow-unmeasured` downgrades it; landed in `55834a0d`. The D-IMPL is **D-IMPL-277**; no separate D-IMPL is owed (the "a D-IMPL is owed" clause of the OI-341 row was STRUCK as stale at the W8-0 triage, D-IMPL-279)
- [x] **the arm-B tsquery transformation demonstrated** on OI-364's four probe queries (Kherson, Klyuchevskaya, Spitak, Krakatoa) **plus a negated query and a negated-phrase query**, read-only and BEFORE the S81 pool was frozen (session 81, lane J): artefact `eval/reports/session-81/oi341/fts-ab-demonstration.json` (leg outputs under `eval/reports/session-81/oi341/fts-ab/`). `eval/tools/oi341_fts_ab.py::relax_tsquery` is committed with unit tests over all four measured shapes; the bare-`replace('&','|')` refusal is pinned at `970f4203` (re-review B-N1). ⚠ The re-pool did not re-take this demonstration and did not need to: the FTS arms are byte-identical between the two pools (see the churn-composition line below), so the transformation under test never moved
- [x] **`eval/real/gold/retrieval/` created by the fold tool** (session 81, pack commit **`219617d4`**; re-emitted by the Rev-2 fold at **`3e8c336b`**) with its `manifest.json` carrying `gold_frame: "canonical"` — today `version 1.1.0-silver-real-repool`, `content_hash 0625033f…`, 103 items, `pool_sha256 a427db4b…`, `silver_sha256 37ca7dab…`, `repool_of 4837021f…`. The task half likewise: `eval/real/gold/task/manifest.json`, 44 items, `content_hash 4d8501c7…` (UNCHANGED across the re-pool)
- [x] **the `.gitignore` negation for this pack landed in the pack's own commit** — RULED (owner, session 81): the pack IS an explicit exception to the `eval/real/gold` ignore and is COMMITTED; landed with `219617d4`
- [x] **the scaffolding-injection config state read from live `km.toml` and RECORDED** (read 2026-09-14, `km.toml:778-784`): `[scaffolding] link_precision_trust_min = 0.85`, **`link_precision_measured = 0.333`**, `topic_pages_cap = 2`, `concept_edge_predicates = ["implements", "conforms_to", "instance_of", "uses"]`. Because `0.333 < 0.85`, **live instance→concept topic-page injection is OFF** for every answer this pack scores (Design §9 trust gate; `link_precision_measured` — NOT a `km.strata_gates` row — is the source of truth for that gate, and it still carries the Wave-4 SYNTHETIC reading of OI-20, never re-measured on the real corpus). Consequence stated so no reading is mis-attributed: the task pack's 8 `scaffolding`-stratum questions are answered with scaffolding injection OFF
- [x] **RE-RECORDED 2026-09-14 (Rev 2), closing the session-83 OPEN item below.** The `ru-en` top-up ran with **`--qid-start 123`** (NOT the plan's `--qid-start 95`), seed 84, `--target ru-en=8`: 8 seeds drawn, **7 authored** (`ret-0123…0130` minus `ret-0126`). A SECOND top-up ran in session 86 for the `en-ru` pair: **`--qid-start 131`**, **seed 86**, `--target en-ru=3` with `--exclude-docs` over the shipped seeds (58 `excluded_shipped_doc` refusals), 3 seeds drawn `ret-0131…0133`, **2 accepted** (`ret-0131` techdoc, `ret-0133` html table) and **1 refused** (`ret-0132`, boilerplate) — `eval/silver/retrieval-oi341/repool-s86/topup-en-ru/draw/draw-manifest.json` (`qid_start: 131`, `seed: 86`), queries `topup-en-ru/queries.jsonl`, refusal `topup-en-ru/refusals.jsonl`. Both top-ups are inside the frozen pool `a427db4b…` (107 queries). The session-83 text is kept verbatim:
- [x] **OPEN (session 83, W8-1 lane F) — CLOSED by the line above:** `eval/tools/oi341_subject_draw.py` gained three top-up
      flags (`--target <pair>=<n>`, which also SKIPS the task-subject draw; `--qid-start <n>`;
      `--exclude-docs <seeds.jsonl>`, keyed on sha256 and refusing an unmatched key) for the ru-en
      top-up draw (seed 84, 8 seeds, 7 authored). Legitimate because this document is UNPINNED; a
      default run's manifest key set and order are unchanged (pinned by a golden key-list test) and
      its seeds are unaffected by the flags. ⚠ the top-up mints `ret-0123…0130`, NOT the plan's
      `--qid-start 95`: the shipped draw already minted `ret-0001…0122` and `ret-0095…0102` are live
      `ru-en` queries in the frozen pool (98 authored rows, 94 in the pack; 17 `ru-en` queries, not
      the plan's 16). Must be re-recorded here before this document is pinned.
- [x] **RE-PRE-REGISTERED 2026-09-13 (session 86, W8-2 step 5 — the RE-POOL on the FROZEN stack, D-IMPL-282; plan
      `docs/plans/wave-8/w8-2-step5-window2-prep-plan.md` §1 rule 6), written BEFORE any shard was dispatched:** the
      pool was rebuilt on the clone `km_surge` with the session-81 ruled depths (10 × 6 arms + 5 + 5 negatives, seed 86)
      over 105 queries (98 authored + the 7 accepted `ru-en` top-up rows `ret-0123…0130` minus `ret-0126`) → NEW pool
      sha256 `f809ff7fbd19…` (`eval/silver/retrieval-oi341/repool-s86/pool/`), pool sizes 29–49, mean 39.4. The diff
      against the frozen S81 pool (`4837021f…`, `eval/tools/oi341_pool_diff.py`, `repool-s86/pool-diff.md`): kept
      3,087 / **new 1,046** / left 765 pairs (98 q / 3,852 → 105 q / 4,133); the 24 `ru-en` queries clear the
      Design-§9 floor of 20 (OI-384). **The labelling round is budgeted on the MEASURED volume: pass 1 = 1,046 pairs in
      3 Fable lanes (349 / 349 / 348 — the S81 lane size ≤ 482), pass 2 = the pass-1 output + ≈ 12 canaries per shard
      (min 8), pass 3 = the pass-2 additions (unknown until pass 2).** Only NEW pairs are labelled (rule 5 of the plan):
      2,999 of the 3,087 kept pairs carry a translatable pass-2 verdict through the S81 canary registry (committed as
      `pass2-input/canary-registry-s81.json`, sha `9e7f6f60…`); the 765 LEFT pairs (8 relevant ≥ 2 in the S81 silver)
      are written to `superseded-by-repool.jsonl` and COUNTED, never deleted. Rubrics unchanged: pass-1 / pass-2 / pass-3
      shas recorded in `pool-diff.md`. Chunk-text drift assertion on the clone: 978 NEW chunks, 0 mismatched. **Composition of the churn (Fable review of
      the diff tool, `eval/reports/session-86/reviews/lane-P-round1.md`, MAJOR-1):** on the 98 carried queries the
      `dense_text`, `fts_and`, `fts_or_relaxed` and `subject_seed` sources are BYTE-IDENTICAL between the two pools — the
      fix loop touched no retrieval arm — and only `dense_visual` moved (118 swaps over 42 queries, plus their fused
      consequences); 706 of the 771 carried-query new pairs and 704 of the 765 left pairs are the seed 81 → 86
      random-negative REDRAW. The 1,046 are labelled as measured (negatives are calibration, PREREG §2.4). **Decision
      (controller, MAJOR-2): the 88 kept pass-1 records whose S81 pass-2 verdict was consumed by a canary replacement
      (46 grade-3) are RE-AUDITED in the session-86 pass 2** — pass-2 lines only, never re-graded (§2.3).
- [x] **pool sha256, silver sha256, serving pin and config pin FILLED IN — every `TBD` above is gone** (Rev 2, 2026-09-14): pack identity `oi341-retrieval-silver:a427db4bb545:2026-09-14:37ca7dab0ca9`, pool `a427db4bb545…db69`, silver `37ca7dab0ca9…202c`, the four-alias serving pin from `eval/reports/session-86/e6-w2/fit-census.md` (captured `2026-09-13T23:15:15Z`) and the `[retrieval]` / `[system].phase` / `composer-v4+reasoning` config pin read from `km.toml` on 2026-09-14. **No `TBD` token survives anywhere in this document** (review round 1, MINOR-2). The two that stood in §4 — the proposed membership floors of Bars 1 and 2 — are RESOLVED BY CITATION rather than left open: the floor a run reads is **0.95 by a NON-MODEL harness mechanism either way** (`km.evalx.runner.DEFAULT_MEMBERSHIP_FLOOR`, `runner.py:494`, rendered flagged `"(default floor — not configured in [gates])"` at `runner.py:519`); what the owner runline `scripts/w8-2/w8-2-14-gates-membership-floors.sh` (`3fb5b891`, written, NOT YET APPLIED — `km.toml [gates]` carries neither key) adds is the RECORD that an owner chose it. The pin does not wait on it (§8 amendment 3)
- [ ] **a Fable adversarial review of this document** **and** of the plan (D-IMPL-183: any plan likely to run > ~1 h gets a pre-execution review immediately before execution). ⚠ **DELIBERATELY LEFT OPEN by this lane.** The plan half is DONE — `eval/reports/session-86/reviews/plan-round1.md` (5 MAJOR / 9 MINOR, all folded; MAJOR-2/3/4 and MINOR-3/4/7 are the ones that reach this document). The DOCUMENT half is dispatched by the CONTROLLER on **this Rev 2 text**, round 1 → fold → verify, and the tag `w8-2-pin-oi341-prereg` is created only after it closes — a lane cannot review its own closure, and the pin must not precede the review
- [x] **owner sign-off that the gated set is exactly the two membership bars — RULED (session 81)**

### §6 — Rev 2 closure record, 2026-09-14 (session 86, W8-2 step 5, lane F). APPENDED; the session-86 lines above are unchanged.

- **THE FINAL FOLD (commit `3e8c336b`; `eval/silver/retrieval-oi341/repool-s86/silver-final/fold-report.json`).**
  Pack `1.1.0-silver-real-repool` over pool `a427db4b…` and silver `37ca7dab…`:
  **retrieval 103 queries** (`content_hash 0625033f…`), **4,165 silver records** = 276 judgments +
  3,833 not-relevant + 56 drops. **Strata: en-en 27 · ru-ru 23 · en-ru 22 · ru-en 22 · visual 9 —
  every pair at or above the Design-§9 floor of 20, so OI-384 is DISCHARGED** (the S81 pack's
  `ru-en` 16 and the interim 105-query fold's `en-ru` 19 are both cleared; the `floor_waiver` row
  goes). **Task 44 questions UNCHANGED** (`content_hash 4d8501c7…`, point 16 / synthesis 12 /
  scaffolding 8 / contradiction 8; 22 with `required_citation_docs`, 22 report-only with `[]` —
  OI-387's counts now carried in the manifest). **4 UNANCHORED queries, by id: `ret-0006`,
  `ret-0079`, `ret-0124`, `ret-0125`** (no relevant judgment survives for them). **11 disputes**
  (dispute rate 0.0026, all `LABEL_WRONG`), **3 additions entered, 0 refused**, **drops 56** =
  55 `off_pair_language` + 1 `no_manifest_row`, `quote_ambiguous_in_chunk` 0,
  `unlabelled_chunk_language` 0. **`canary_replaced` 37.** **765 pass-1 records superseded by the
  re-pool** (`pass1_records_outside_pool`, written to `superseded-by-repool.jsonl` +
  `superseded-by-repool-additions.jsonl` with the old pool sha `4837021f…`, COUNTED, never deleted;
  765 S81 pass-2 verdicts and 0 pass-3 verdicts fell outside the new pool). Conservation identity,
  extended for the re-pool and pinned by test:
  `pass1 − canary_replaced + additions_entered == judgments + not_relevant + drops + superseded +
  disputes_from_pass1 + superseded_by_repool` (`pass1_records_read` 4,976). `km-eval validate` clean;
  `km-eval hash --write` written.

- **CANARY CATCH — 13 of 13 lanes caught 100 % of their planted canaries** (`fold-report.json`
  `canary_catch`, computed by the CODE carrier, not by hand): lanes **1–12 planted 12 / caught 12
  (rate 1.0000)** each and lane **13 planted 3 / caught 3 (rate 1.0000)** — 147 planted, 147 caught,
  0 `OK`, 0 `MISSING`, every lane above the 0.70 acquiescence floor. Lanes 1–8 are the S81 round,
  9–11 the S86 re-pool round, 12 the en-ru top-up pass-1 shard and 13 its second audit shard
  (seed 87, 3 canaries). Controller record: `repool-s86/silver/canary-catch-s86.json` (lanes 9–11,
  12/12 each, written AFTER the fold). Registries, committed: `pass2-input/canary-registry-s81.json`
  (`9e7f6f60…`), `repool-s86/registry/canary-registry-s86.json` (`e8218f0f…`),
  `repool-s86/topup-en-ru/registry/canary-registry-s86-topup.json` (`32ac79ed…`) and
  `…-topup-b.json` (`e5121057…`). ⚠ A perfect catch rate in every lane is recorded WITH the OI-340
  lesson: it is consistent with indistinguishable canaries and also with a distinguishability the
  accounting cannot see; the per-shard nonce remains a NAMESPACE, never a seal (§2.3).

- **OI-385's `off_pair_language` rule — stated plainly, because this is the FIRST pack folded under
  it.** The rule filters a relevant judgment whose chunk's `km.chunks.language` is not the language
  side its `pair` stratum names, so a per-pair row is a per-pair reading. It **landed AFTER the S81
  fold**, at commits **`a2e08836`** ("the fold filters relevant judgments to the pair's document
  language") and **`056092b7`** (r2: pair keyed on `doc_language`; "unlabelled" is its own outcome;
  order fixed). **The committed S81 pack was never re-folded under it**, so the S81 numbers
  (retrieval 94, `content_hash 216a69c8…`) were produced by a fold that did not apply it — they are
  NOT comparable judgment-for-judgment with this pack's. **This Rev 2 pack is the first folded under
  the rule, and it drops 55 judgments**, `ret-0060` and `ret-0081` among the queries that lose
  judgments to it (both still ANCHOR; the 4 queries left unanchored are the ids listed above).
  The rule is REPORTED, never silent: `drops_by_reason` rides in `fold-report.json` and in both pack
  manifests.

- **The PER-LANE canary-source rule — an AMENDMENT BY CITATION of §2.3, landed in code
  (`b56ce6e1`, `8604114c`; lane F-harness, `eval/reports/session-86/lanes/lane-F-harness-report.md`
  round 2).** §2.3 already rules that a canary REPLACES the pass-1 record it was derived from and
  keeps its id; what was NOT stated, and is stated here, is that **replacement is a property of a
  LANE, not of the pack**. The rule, as built and tested: every pass-2 verdict is placed in the lane
  whose namespace minted it (`lane_maps_from_registry` → `CanaryLane(index, lane_id, id_map,
  source_ids)`, `assemble(lanes=…)`); a canary's own verdict is discarded in that lane; **a record
  replaced by a canary in lane X SURVIVES on a verdict from a lane that did NOT replace it**; where
  two lanes both judged it, **a non-`OK` WINS over another lane's `OK`**; and a record is excluded as
  **`canary_replaced` only when EVERY lane that audited it replaced it**. A record NO lane audited
  keeps its `MISSING` dispute — unaudited is not replaced. Why it matters, measured: the pack-wide
  reading dropped the 88 S81 canary-replaced records a SECOND time although S86 lanes 9–11 had
  audited every one (`canary_replaced` 111 = 88 + 23), and on the 78-record top-up shard the 12
  transplants consumed all 5 of its genuine grade-3 records, leaving those queries anchoring nothing.
  **PREREG refusal 7 now has a CODE carrier** (MINOR-3 of the F-harness review): `canary_catch_census`
  computes each lane's catch from its OWN planted ids vs its OWN verdicts, off the RAW pass-2 map
  BEFORE the pool restriction (a canary on a pair that later left the pool still counts against its
  lane), writes `canary_catch` into `fold-report.json`, and `canary_catch_refusal` makes the CLI
  **exit 2 naming the lane** before anything is written. The S81 replay is byte-identical under the
  change (`silver-final.jsonl`, `queries.jsonl`, task `questions.jsonl`, `superseded.jsonl`,
  `excluded-disputed.jsonl` all unchanged; only `fold-report.json` gains keys).

- **§2.3 note — the 88 re-audited pass-2 lines.** The controller decision recorded in the
  2026-09-13 line above (MAJOR-2 of the lane-P review) was EXECUTED: the **88** kept pass-1 records
  whose S81 pass-2 verdict had been consumed by a canary replacement (46 of them grade-3) were
  **re-audited in the session-86 pass 2 — pass-2 lines only, never re-graded**. Outcome under the
  per-lane rule: **75 of the 88 ENTERED the silver**, **13 were re-replaced by an S86 canary** in
  lanes 9–11, 0 disputed, 0 outside the pool (88 = 75 + 13). That is why `canary_replaced` reads
  **37** — the S86 lanes' own planted sources — and not 111.

- **Pairing hygiene for the legs that read this pack (plan review MINOR-3).** The two task legs —
  known-worse (session 81's run 1 per-question readings, labelled "different serve (no reasoning
  parser), session 81") and known-better (the frozen code) — must run from the **SAME
  `eval/real/gold/task/` bytes**, after the pin. §3 rule 9 already requires one variable per
  comparison; this states the pack-file half of it, and the fold's re-emission of the 44 questions
  is byte-identical (`content_hash 4d8501c7…`, unchanged across the re-pool) so the pairing holds.
  A pair whose two sides carry different `gold_manifest_content_hash` values is not a paired
  reading and must not be quoted as one. ⚠ **On RU questions this pair carries a THIRD variable and
  must say so** (review round 1, MAJOR-2): the TRANSLATION state of the rerank query. Session 81's
  run 1 ran on the pre-parser serve with `rerank_translate` WORKING; run 3 — the frozen
  configuration — failed it on 147/147 RU items and fell open to the untranslated query. So a RU
  known-worse / known-better comparison varies serve, code AND translation state, and every RU task
  reading of run 2 is labelled with its translation state (`rerank_translate OFF (fail-open)`, or
  `fixed` if the owner takes §8 amendment 2 option (a)). The EN half is unaffected — the lever is
  `"ru"`-scoped.

- **LANE 13 — A CONTROLLER WAIVER OF REFUSAL 11, recorded here BEFORE the pin (2026-09-14, review
  round 1 MAJOR-3).** §5 refusal 11 refuses a pass-2 shard realising fewer than **6** canaries, and
  the 2026-09-13 re-pre-registration line says "≈ 12 per shard (**min 8**)". **Lane 13 realised 3.**
  The runline, verbatim:
  `python eval/tools/oi341_shards.py pass2 … --lanes 1 --canaries-per-shard 3 --min-canaries 2 --seed 87 --lane-offset 12`
  (registry `repool-s86/topup-en-ru/registry/canary-registry-s86-topup-b.json`; the effective planting
  seed is 100 = `--seed 87` + the lane offset). **Reason, and it is why the waiver is legitimate rather
  than an oversight:** the en-ru top-up pass-1 shard is 78 records carrying only **5 genuine grade-3
  records**, and lane 12's 12 transplants — which can ONLY target grade-3 records — consumed all five,
  so under the per-lane canary rule those five would have entered on no surviving pass-2 verdict at all
  and both top-up queries would have anchored nothing. A SECOND independent audit lane with a small
  canary set was the feasible remedy; the same 78-record feasible pool caps the realisable canaries at
  3. The per-lane rule then lets lane 13's verdicts stand on the records lane 12 replaced. **This is a
  WAIVER of refusal 11 (floor 6) and of "min 8" FOR THIS SHARD ONLY**; refusal 11 itself is unchanged
  and stays verbatim in §5, and no other shard is covered. ⚠ **The caveat, stated with the number:**
  lane 13's catch rate is **3/3 = 1.0000 on a DENOMINATOR OF 3** — a single miss would have read 0.67
  and failed the 0.70 floor, so the lane's acquiescence evidence is thin by construction and must never
  be quoted as if it carried a 12-canary denominator. Owner ratification: **PENDING** (recorded, not
  assumed).

- **The re-pool's churn, re-stated on the FINAL pool.** The 107-query pool `a427db4b…` is the
  105-query re-pool `f809ff7f…` plus the two accepted en-ru top-up queries; **the 105 carried
  candidate sets are byte-identical** between the two (`20fc23c4`). Against the S81 pool the
  composition finding stands and is load-bearing for §6b's pool-validity rule: on the 98 carried
  queries `dense_text`, `fts_and`, `fts_or_relaxed` and `subject_seed` are **BYTE-IDENTICAL** — the
  W8-2 fix loop touched no retrieval arm — and only `dense_visual` moved, with its fused
  consequences; the bulk of the churn is the seed 81 → 86 random-negative redraw
  (`repool-s86/pool-diff.md`).

## 6b. This pack is E6 window 2's yardstick (owner ruling, session 81)

The owner has ruled that this pack is what **E6 window 2** — the deferred 27B **generation**
candidate (R22 / D-IMPL-252) — is measured against. Window 2 keeps its own per-window machinery
(`bars-w2-retrieval.toml` + `aliases-overlay-w2-retrieval.json`, frozen by the tag
`e6-pin-w2-retrieval`) and takes from here: the frozen gold and pool shas, §3's scoring rules
verbatim, the task half as the generation yardstick (`gold_answer` / `expected_facts` /
`required_citation_docs`, paired per arm), the answer-language check per arm, and the membership
bars as its pre-flight. **The pool stays valid only while the RETRIEVAL stack is unchanged** — a
generation swap does not move the candidates, but any embedder, reranker or FTS-arm change forces a
re-pool (and re-labelling of the affected judgments) before that arm can be scored. Window 2 pins
its own bars and owes (a)–(d) on each of them; run 1's report-only readings do not transfer as bars.
Details: the plan's §13.

## 7. No-edit rule — **IN FORCE from the tag `w8-2-pin-oi341-prereg`**

> **Rev 2, 2026-09-14:** this rule is no longer prospective. Rev 2 IS the pinned revision: from the
> moment the annotated, PUSHED tag `w8-2-pin-oi341-prereg` exists on the commit carrying this text,
> **no bar, rule, refusal, floor or number in this file may be edited** — and the prohibition is
> ENFORCED, not trusted: `km-eval run --prereg` resolves the tag, asserts the file is tracked, and
> refuses with `PreregPinError` if `git diff --quiet <tag> -- <path>` is non-empty. Every correction
> after that point is made **BY CITATION** (in the run record, or as a new numbered amendment in §8
> of a superseding document), never by rewriting this one. The single §6 box still open — the Fable
> adversarial review of this document — is closed BEFORE the tag is created, not after; a fold of
> that review is an edit to an UNPINNED file and is legitimate, an edit after the tag is not.

The Rev 1 statement, kept verbatim: once Rev 1 is pinned by an annotated, pushed tag, this file is frozen: no bar, rule, refusal or
floor may be edited. Only derived probe outputs may be written into the pack directory, between the
freeze and the run. A correction after pinning is made **by citation** in the run record, never by
rewriting a frozen measurement or rule — the discipline the Design baseline and
`PREREG-strata-silver` §3 use.


## 8. Rev-2 amendments BY CITATION (2026-09-14, session 86, W8-2 step 5 lane F)

Three reconciliations that belong to this pre-registration but correct documents rather than rewrite
them. Each is an amendment **by citation** in the sense §7 uses: the cited text stands, and this
section says what now governs.

### Amendment 1 — the answer-language SPLIT: one GATE, one WITNESS (amends §3 rule 8; reconciles `PREREG-e6-w2` §4.3 and `[OPEN-4]`)

§3 rule 8 names `km.ingest.langdetect.predict_top_label` as the answer-language instrument.
`bars-w2-retrieval.toml` points at `tier2.language_policy_count`. **Two instruments for one bar is
how a verdict becomes unauditable** (`PREREG-e6-w2` §4.3), so the split is pinned here, and it is a
split, not a preference:

* **THE GATE is `eval/tools/model_validator/tier2.py::language_policy_count`** —
  `dominant_script` vs `script_of_code` through `km.common.lang`: **script-level, with NO model in
  the loop**. D-IMPL-191 requires every zero-tolerance rule to name a NON-MODEL mechanism, and of the
  two candidates only this one is. Its decision rule is a **bare MAJORITY of letter shares** (0.5, no
  threshold) and its own honest limit rides with it: `comparable: false` once a second Latin-script
  language is activated — script cannot separate `en` from `de`.
* **`km.ingest.langdetect.predict_top_label` (fastText `lid.176`) is the REPORTED SECOND WITNESS,
  never the gate.** It is the finer reading and it **calls a MODEL** (`langdetect.py:361-375`,
  `_get_model().predict(...)`). It is reported BESIDE the gate, never merged with it; **where the two
  disagree, the disagreement is the finding** (on the 31 frozen §G.10 answers they do not disagree).
* §3 rule 8's requirement that the reading never be merged with the router's `query_language` or
  `answers.answer_language` is UNCHANGED and applies to both instruments — a bar read off
  `answers.answer_language` is a bar on the router agreeing with itself (E-final's "29/31").
* The (c) and (d) evidence for the GATING instrument is the §6 pair closed above
  (`eval/reports/session-86/e6-w2/bars-evidence-repool/bars-evidence.md`). It reports
  `gateable_candidate: true` as a RECOMMENDATION; **the owner rules the gated set at acts 14a/14b**,
  and nothing here pins a bar. `[OPEN-4]` of `PREREG-e6-w2` is CLOSED by this amendment on the
  PREREG-oi341 side; its window-2 side (the toml bound and the leg that stopped recording
  `language_policy.status = "not_measured"`, `799505d8`) is that document's to close.

### Amendment 2 — `[OPEN-8]` of `PREREG-e6-w2` CLOSED by citation: no retrieval-stack change between this pack's run 2 and the E6 bracket

`[OPEN-8]` asks for confirmation that no retrieval-stack change is scheduled between the OI-341 leg
and window 2 — specifically OI-364's relaxed-FTS A/B and any `tau` or arm-weight re-pin. Confirmed
with **one RULED EXCEPTION, named first**, on two citations and two conditions:

0. **ONE retrieval-code change IS ADMITTED after the freeze, by owner ruling** (review round 1,
   MAJOR-2), so "no retrieval-stack change" is not literally true and must not be read as such: the
   ROUTER's `_classify` call stops inheriting the serve's thinking default (`b4b72c47`, plan §8;
   **D-IMPL-284 re-freeze owed**, and being extended under the second owner ruling that decides
   `enable_thinking` per `km-generate` call site — **no serving change**). **What it does NOT touch:
   the POOL.** The pool's six arms are `dense_text`, `dense_visual`, `fts_and`, `fts_or_relaxed`,
   `fused_a`, `fused_b`, plus the subject seed and the 5 + 5 negatives (`pool-manifest.json`
   `arm_candidates_total`) — **no reranker, no router, no translation call reaches any of them**.
   Therefore **the pool, the silver and the pack identity `a427db4bb545 : 37ca7dab0ca9` STAND**, and
   §6b's re-pool trigger does not fire for a router or a translate fix: that trigger is for the
   EMBEDDERS, the RERANKER and the FTS arms.
1. **D-IMPL-282 (the W8-2 baseline freeze, owner act 10, code `7157eedf`) consequence 1: "after this
   freeze no retrieval code changes until the 27B ruling"** — any change re-opens step 5. This pack
   was re-pooled and re-labelled ON that frozen stack, which is why the re-pool exists at all.
2. **OI-364 is a NO-ADOPT reading** (D-IMPL-281; the relaxed-FTS arm is not adopted), and
   `[retrieval].tau` / `arm_weight_*` are MEASURED-AND-DELIBERATELY-UNCHANGED under D-IMPL-176 — no
   re-pin is scheduled. §3 rule 10 forbids re-pinning any `[gates]` threshold from this run in any
   case.
3. **`rerank_translate` under the default-thinking serve is an OPEN FINDING, and it IS in the
   retrieval path** (`eval/reports/session-86/reviews/router-fix-round1.md` MAJOR-1): the translate
   call failed on **147 of 147 `query_language == ru` items in run 3** — the FROZEN run — and 144/147
   in the repeat, 0 in run 2 (`LLMEmptyAnswer`: the 192-token budget consumed by the reasoning trace,
   the 384-token retry empty, `rerank_query_for` FAILING OPEN to the untranslated query). The lever is
   `[retrieval].rerank_translate_query = "ru"` (OI-217 lever B), and this is the POINT-RETRIEVAL path
   every RU task question takes through `/ask`. ⚠ Plan §8's "the re-pool is unaffected (the router is
   not a retrieval arm)" was written before this reading; it remains TRUE of the pool (point 0) and
   says nothing about the reranked readings. **Before run 2's task legs the owner rules ONE of:**
   (a) fix the translate call — a SECOND admitted retrieval change, same mechanism, same D-IMPL-284
   re-freeze; or (b) run with translation failing open and **label every RU task reading
   `rerank_translate OFF (fail-open)`**. Either way the RU half of run 2 is **not comparable** with
   session 81's run 1 on RU questions, and §6's pairing-hygiene paragraph names that third variable.
4. **The last condition, stated as ruled, not as done: OI-364's act 9 is a SEPARATE OWNER ACT and is
   still PENDING** (D-IMPL-282 records it as such). The recommendation put to the owner is NO-ADOPT.
   **Act 9 ruled as recommended is the LAST condition of this closure**: were the owner to ADOPT the
   relaxed arm instead, that is a retrieval-arm change, and by §6b it forces a re-pool and a
   re-labelling of the affected judgments before any arm may be scored on this pack — the closure
   would then be void, not merely amended.

### Amendment 3 — the two `[gates]` membership floors are NOT in `km.toml` yet

§4 Bars 1 and 2 propose **0.95**. Their stale `TBD` parentheticals were REPLACED pre-tag (review MINOR-2) with the mechanism itself, so no `TBD` survives in a gated bar; the bars, the metric and the floor VALUE are unchanged. The status,
recorded here so a run's flag is not read as a defect: the owner runline
`scripts/w8-2/w8-2-14-gates-membership-floors.sh` (commit `3fb5b891`, OI-372 form, no restart
needed) is WRITTEN and **NOT YET APPLIED** — `km.toml` carries neither `retrieval_gold_membership_min`
nor `task_gold_membership_min`. Until it is applied a live run falls back to the harness default
**0.95** (`km.evalx.runner.DEFAULT_MEMBERSHIP_FLOOR`, `runner.py:494`; the gate/metric pairing is `runner.py:486-487`) and emits each bar flagged
**`"(default floor — not configured in [gates])"`** (`runner.py:519`). The floor a run reads is therefore
0.95 either way, by a non-model mechanism; what is missing is the record that an owner chose it. **The pin
does NOT wait on that runline** (review MINOR-2 ruling), and applying the runline does not edit this
document.

### Amendment 4 — `[OPEN-9]` of `PREREG-e6-w2`

`[OPEN-9]` ("PREREG-oi341 Rev 1 must be PINNED, and the pack assembled and scored once, first")
closes when the tag `w8-2-pin-oi341-prereg` is created and pushed on the commit carrying this Rev 2:
the pack is assembled (`3e8c336b`), it was scored once in session 81 (run 1, and OI-386 is exactly
the finding that that run executed against a DRAFT), every `TBD` of §1 is filled, and §6's boxes are
closed but for the review that precedes the tag. The closure is the CONTROLLER's to record against
`PREREG-e6-w2`, by citation of the tag — not this document's to assert.
