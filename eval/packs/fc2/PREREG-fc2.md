# PREREG-fc2 — the FC-2 demonstration (OI-497, R-110-18, W9-B T6, D-6)

**Status: DRAFT, UNTAGGED.** It becomes binding when the controller sets the annotated tag `fc2-prereg` on main after the Fable review. No sample image is sent to the model plane before that tag.

Lane FC2, session 118. Plan: `eval/reports/session-118/lanes/fc2/PLAN.txt` rev 2.
Driver: `eval/tools/fc2_demo.py`. Scorer: `eval/tools/fc2_score.py`. Pins: `eval/packs/fc2/pins.json`, `eval/packs/fc2/pinned-targets.json`.

## 1. Question

R-110-18 (owner, `eval/reports/session-110/owner-rulings.md:186`) rules that figure descriptions are written in the language of the page the figure sits on. A v2 figure prompt names that language. The ruling is CONDITIONAL on this D-IMPL-191 demonstration, run on lane FC's 85 frozen sample figures with v1 as the known-worse arm.

This document pre-registers what is run and what is read. It is not a gate: no `km.strata_gates` row is written and there is no PASS/FAIL (LANE-RULES 11). The owner decides D-6 from the reading:

- **(a)** flip W9-4a row 9 to `prompts/ocr/figure-v2.md`;
- **(b)** keep v1.

## 2. Sample (frozen; pinned)

- **Rows.** Lane FC P06: seed 110, 85 rows, 83 distinct images, 43 documents.
  - A = ru doc, Cyrillic transcription, en caption: 40 of 509
  - B = ru doc, empty or no-script transcription, en caption: 15 of 140
  - C = ru doc, Latin transcription, en caption: 10 of 184
  - D = en doc, Latin transcription, en caption (control): 20 of 1,594
- **Location.** The frozen tree lives only in the main checkout's gitignored tree `eval/reports/session-110/lanes/fc/local-only/`: 83 images and 1,573 PageText JSONs.
- **Pins** (from lane FC2 probe p01):

| What | Pinned value |
|---|---|
| Whole frozen tree (`frozen_sample_manifest_sha256`) | `dd8c8d392c4a9dcf724fcdb0e95b16421412a0380c93a5999bef449dc00ea65f` |
| P06 file | `9aead0d63004464357d819232061e625639c66348d7e02634fcc6564dc178e4a` |
| P06b listing | `98a7a73b869f7de1c1174342d0c77fcec63d8b550db8e3054495e8207641cc8f` |

  The driver re-hashes the whole tree before any call.
- **Sample size.** N = 85 figures per run.

## 3. Arms, runs, order

| Arm | Prompt | sha256 |
|---|---|---|
| v1 (known-worse) | `prompts/ocr/figure-v1.md` | `ec042942d88621f0d361970911deb9bdadd04d258d6195d8638a88fb10ae479a` |
| v2 | `prompts/ocr/figure-v2.md` | `60e301cecfcaa065453f4f4784679f3fdeb50fee5e8e4ff40cebf292112a8f4c` |

- **Runs.** Two per arm, in the order v1a, v2a, v1b, v2b: 340 km-ocr calls (controller ruling C-1). The order is enforced twice: a live demonstration refuses any other `--runs` value, and the scorer refuses a run log whose execution order is not exactly this one (§5.9).
- **Held equal across arms:**
  - the production figure stage `prepare_figures(sha, ctx, force=True)`;
  - `[ocr].figure_max_tokens` = 512;
  - `ocr_page`'s temperature 0.1;
  - the OI-57 cache bust.
- **Only change.** The driver changes `[ocr].figure_prompt_path` in a DEEP COPY of km.toml. km.toml itself is never written.
- **Targets.**
  - v2: the stage computes the target per figure. The expected targets are pinned row for row in `pinned-targets.json` (from lane FC2 probe p02): ru for 65 rows (A 40, B 15, C 10), en for 20 (D).
  - v1: carries no target slot, so the stage computes NO target.

## 4. Serve (pinned)

**Today's serve.** km-ocr is the owner's R-118-1 serve, as the engine reports it (lane FC2 probe p03):

| Field | Pinned value |
|---|---|
| `root` | `Qwen/Qwen3-VL-8B-Instruct` |
| `vllm_version` | `0.1.dev21553+gab86b7073.d20261001` |
| `cache_dtype` | `fp8` |
| `block_size` | `16` |
| `enable_prefix_caching` | `True` |
| `max_model_len` | 32768 |
| `served_id` | `km-ocr` |
| `engine` | `http://gpu-node-3.local:8005` |

The full set is in `pins.json` `serve_identity`. The checkable-answer probe on this serve: `eval/reports/session-118/serve-bringup/serve-answer-probe-20261002T033606Z.txt` line 17 (`ocr_arith '9345' finish=stop`).

**How identity is compared.** The driver reads the identity at the START and END of every run with `km.common.serving.engine_serve_identity`. It compares with `compare_serve_identity`, which covers ONLY `SERVE_IDENTITY_COMPARED_FIELDS`: served_id, root, max_model_len, vllm_version, cache_dtype, block_size, enable_prefix_caching. **It does not compare `engine`.** The driver therefore ADDS an explicit `engine` equality (Fable r1 MAJOR-1): a relocation with the same weights, build and KV dtype is still a re-serve.

**Re-demonstrate trigger.** Any km-ocr re-serve before the Wave 9 re-ingest re-triggers this demonstration.

**Where the stored v1 captions came from** (Fable r1 MINOR-2, by key). They were minted by the figure stage during the E-final drain (sessions 105-106). The `km` store that lane FC read in session 110 is the E-final store. The serve at the drain's start:

- `eval/reports/session-106/e-final/serve-answer-probe-20260923T150819Z.txt` line 6: `root km-ocr ['Qwen/Qwen3-VL-8B-Instruct']`
- `eval/reports/session-106/e-final/serve-identity-20260923T150819Z.txt` line 2: `km-ocr 0.29.1rc1.dev452+g3df4ae153.d20260921 km-ocr Qwen/Qwen3-VL-8B-Instruct none 32768 30720`
- The KV dtype was not read then.
- Later, `docs/CURRENT-STATE.md` at 9c96db163, line 18, reads every ingestion engine on vLLM `0.30.1rc1.dev193+gddd6fbca1.d20260926`.

So the stored captions and today's serve share the weights but differ in build, host and (possibly) KV dtype.

**Why that does not confound the readings.** Both arms run on TODAY's serve, so every contrast X1-X3 is within one serve. The stored captions enter only as the reading-(i) FLOOR. That floor (0 ru in every stratum) is a property of the strata's CONSTRUCTION: P06 selected caption_lang = en rows. The old serve conditions only which figures are in the sample (controller ruling C-3). No comparison is made with the stored captions beyond that floor.

## 5. VOID (any one voids the whole demonstration; a VOID run is never scored)

Conditions 1-7 stop the run when they fire. Condition 8 is checked at the END: km.toml is read into memory once at start, so the in-memory copy is what ran, and a later edit only marks the run's provenance void. Condition 9 is checked by the scorer.

1. The frozen tree, the P06 file or a prompt file does not hash to its pin.
2. A run's calls ≠ 85.
3. A run's `prompt_targets` are not its arm's expected set:
   - v1 must have none;
   - v2 must equal `pinned-targets.json` row for row.
4. Fence-count invariant fails: after a run, an accepted figure must carry exactly one `figure-text` block and every other figure none.
5. The identity at a run's start or end differs from `pins.json` on a compared field, OR on `engine`, OR a compared field is unreadable.
6. A transport or admission failure escapes the stage. The stage raises on those by design.
7. `KM_DISPATCH_URL` is unset on a live run (the driver must self-admit through `/acquire`).
8. km.toml's bytes differ at the end from the start (checked at the end; see above).
9. The runs were not executed in the pinned order v1a, v2a, v1b, v2b (`fc2_score` refuses).

## 6. Readings (per stratum A/B/C/D, per run)

- **(i) `dlang`.** `km.ingest.langdetect.caption_language(description)` — the FC-1 production label rule. It returns a language code, `mixed` or `und`. The full key set is reported. A code other than ru/en/mixed/und is reported as `other-<code>`, never merged.
- **(ii) `dclass`.** The stage's OWN disposition: `refused:<reason>` (the closed vocabulary of `FigurePrep.refused`), `withheld:scaffold`, `withheld:furniture`, else `accepted`. Reported as per-stratum counts and as the paired transition tables v1a→v2a, v1b→v2b and the noise pair v1a→v1b.
- **(iii) Refusals by reason** per run. Delimiters are shown on their own.
- **Report-only** (no line): `finish_reason == "length"` per run, median description length, stratum C (controller ruling C-2), mixed/und/other counts.

No LLM output is compared with any other text (OI-487). Only labels and classes are compared.

## 7. Expectation lines (each MET / NOT MET; `fc2_score.rule`)

| Line | Statement |
|---|---|
| **X1** (A, B each) | In BOTH v2 runs, #(dlang = ru) ≥ ceil(0.8 n): A ≥ 32/40, B ≥ 12/15. AND in BOTH v1 runs, #(dlang = ru) ≤ floor(0.2 n): A ≤ 8, B ≤ 3. |
| **X2** (D) | In BOTH v2 runs, #(dlang = en) ≥ 19/20. |
| **X3a** (refusals do not rise) | Over all 85: the mean #refused:* over the v2 runs ≤ the v1 mean + max(2, \|v1a − v1b\|). |
| **X3b** (dispositions do not move) | mean(C(v1a,v2a), C(v1b,v2b)) ≤ C(v1a,v1b) + 3, where C(x,y) = the number of figures whose dclass differs between runs x and y. |

**Mapping to D-6.** D-6 (a)'s condition, "A/B move to ru, D stays en, refusals do not rise", is X1 + X2 + X3a. X3b is the FC plan's "(ii) does not move".

**The margins are conventions.** 0.8 / 0.2 / 1 / 2 / 3 are pre-registered CONVENTIONS, not measured noise floors (the D-IMPL-253 caution). Surviving them is not evidence beyond the counts themselves.

**X3b's noise term can be loose.** The noise pair (v1a, v1b) spans two intervening runs, while each contrast pair is adjacent. Slow drift would therefore inflate the noise term and loosen X3b (Fable r1 NIT-3). The serve-identity guard bounds that drift.

**Computed from frozen data before any run** (lane FC2 probes p02 and p05):

| Quantity | A | B | C | D |
|---|---|---|---|---|
| Ceiling: rows v2 names Russian | 40 | 15 | 10 | 0 |
| Floor: stored v1 captions reading ru | 0 | 0 | 0 | 0 |

D has 20 rows named English. Every bar is reachable and above the floor.

**Constructed known-worse tables** (p05, pinned equal to `fc2_score.rule` by `tests/unit/eval_tools/test_fc2_score.py`):

| Table | Result |
|---|---|
| v2 has no effect | X1 NOT MET |
| v1 already reads ru | X1 NOT MET |
| v2 misfires on English pages | X2 NOT MET |
| v2 breaks the delimiter contract on 10 figures | X3a and X3b NOT MET |
| known-better | all MET |

## 8. Procedure

1. **Rehearsal (D-IMPL-285).** `fc2_demo.py --llm live --rehearse` makes ONE real km-ocr call per ARM (v1r, v2r) on a SYNTHETIC page and figure, and no sample image. It records each arm's target (v1: none; v2: ru), class, dlang and finish_reason, plus the identity pair.
2. **The run.** `fc2_demo.py --llm live` runs v1a, v2a, v1b, v2b. It runs only after the `fc2-prereg` tag AND the controller's go in the gpu-node-3 order ROW4 → FC2 → DOTS. Launch and stop:
   - `setsid nohup python eval/tools/fc2_demo.py --run-root R --llm live --pidfile R.pid > R.out 2>&1 &`
   - the driver writes its OWN pid to `R.pid` as `main()`'s first act; `$!` after `setsid nohup … &` is the dead parent and is never used;
   - the only legal stop is `kill -TERM $(cat R.pid)`;
   - poll in the foreground in loops of at most 9 minutes.
3. **Fan-out (OI-390).** Documents run on a pool of width k = `resolve_fanout_width(["km-ocr"])` (8 at plan time). Inside a document, the stage's own run_fanout applies. Every call goes through `/acquire`. k and the max in-flight count are logged.
4. **Thread safety.** lid.176 is loaded on the main thread, and every target resolution is serialised under one lock.
5. **Score.** `fc2_score.py --run-root …` produces counts only.
6. **Review and relay.** The controller dispatches the Fable reading review and relays the numbers after it (R-115-2).
7. **What is committed:**
   - `run_log.json`: operational facts only — calls, k, max in-flight, identities, VOID, local-only sha;
   - `score.json`: aggregates;
   - per-figure rows and descriptions stay in `<run-root>/local-only/`, with their sha recorded;
   - each run's throwaway work tree (copies of corpus PageText) is deleted by the driver once its rows are read back.

## 9. What a reading does NOT say

- **Only these 85 figures, only this serve.** The reading is about the 85 frozen figures on today's km-ocr serve. It says nothing about figure types absent from the sample (e.g. es/zh pages: no such page is in the sample).
- **Caption language, not quality.** It does not measure the retrieval value of Russian captions. M1-M3 of the FC plan (FC-4) are post-re-ingest measurements.
