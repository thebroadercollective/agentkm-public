# PREREG-cap — the figure-cap demonstration (R-118-15, D-11 P1-Q1, row N14)

**Status: FINAL DRAFT (Rev 3) until the controller sets the annotated tag `cap-prereg` on main after the Fable review.** No sample image is sent to km-ocr before that tag and the controller's go. The tag is the binding act; this header line predates it.

Lane CAP, session 118. Plan: `eval/reports/session-118/lanes/cap/PLAN.txt`. Driver `eval/tools/cap_demo.py`, scorer `eval/tools/cap_score.py`. Rev 2 folds Fable r1 (`eval/reports/session-118/reviews/cap-fable-r1.txt`: MAJOR-1, MINOR-1..4, NIT-1..4); Rev 3 folds Fable r2 (`eval/reports/session-118/reviews/cap-fable-r2.txt`: MINOR-A, MINOR-B, NIT-A, NIT-B). Code cites below are stamped @d24d97aa0 (the r2 fold commit).

## 1. Question

R-118-15 (`eval/reports/session-118/owner-rulings.txt` line 16): re-run the 85 frozen FC-2 figures under the v2 figure prompt at higher `[ocr].figure_max_tokens` and read completion, runaway output, time and the chart guard, so the owner can be asked a flip question before the reset GO. A raise is a behavioural delta entering the unrepeatable re-ingest, so D-IMPL-191 requires it to be shown on the frozen set first, against a known-worse arm. This is a demonstration, not a gate: no `km.strata_gates` row, no PASS/FAIL; the decision is the owner's.

## 2. Sample, prompt, serve (all reused from FC-2, tag `fc2-prereg`)

- **Sample.** Lane FC P06: 85 rows (A 40 / B 15 / C 10 / D 20), the frozen tree under the main checkout's `eval/reports/session-110/lanes/fc/local-only/`, re-hashed before any call against `eval/packs/fc2/pins.json` `frozen_sample_manifest_sha256`.
- **Prompt.** v2 only (`prompts/ocr/figure-v2.md`, sha pinned in `pins.json` `prompt_sha256.v2`); the per-figure targets must equal `eval/packs/fc2/pinned-targets.json` row for row (FC-2 VOID 3, enforced inside the reused `fc2_demo.run_one`).
- **Serve.** km-ocr, `pins.json` `serve_identity`; probe p01 (`eval/reports/session-118/lanes/cap/probes/p01_serve_identity.txt`) reads `identity_void: []` against it today (engine `http://gpu-node-3.local:8005`). Identity is read at every run's start and end with `fc2_demo.identity_void` (library compare plus explicit `engine`); any difference VOIDs and stops.

## 3. Arms, runs, order

| Arm | `[ocr].figure_max_tokens` | Role |
|---|---|---|
| c512 | 512 | CONTROL = today's value = the known-worse arm (re-run, not reused) |
| c1024 | 1024 | candidate |
| c2048 | 2048 | candidate |

- **Runs.** Two replicates per arm, interleaved, pinned order `v2c512a, v2c1024a, v2c2048a, v2c512b, v2c1024b, v2c2048b` (510 km-ocr calls). The driver refuses any other order live; the scorer refuses any other order.
- **Why the control is re-run, not reused.** FC-2's v2 rows carry no `completion_tokens` and their ledger latency includes the dispatcher queue (FC-2 review NIT-3); a re-run on the pinned serve inside the same session is the clean control. FC-2's frozen rows are used only for the pre-run known-worse computation (§7, probe p02).
- **Why two replicates.** Sampling runs at temperature 0.1, so finish and disposition counts move run to run (FC-2's v1 noise pair moved 3 dispositions); the rule needs a noise term (K3) and both replicates must clear K1/K2.
- **Held equal** (only the cap changes): the production stage `prepare_figures(sha, ctx, force=True)` through `fc2_demo.run_one`; the v2 prompt; `ocr_page`'s temperature 0.1; the OI-57 cache bust (`src/km/common/llm.py:2096`); `[ocr].llm_read_timeout_s` from km.toml (1000, p01).
- **How the cap is applied.** `cap_config` (`eval/tools/cap_demo.py:83`) returns a DEEP COPY of km.toml with `[ocr].figure_max_tokens` set; the stage reads it at `src/km/ingest/figure_stage.py:1309`. km.toml is never written (end-of-run sha check). Every call's `max_tokens` is metered and must equal the run's cap, else VOID (`eval/tools/cap_demo.py:204`; the known-worse is pinned by `test_a_cap_the_stage_did_not_send_voids`).
- **Fan-out (OI-390).** Documents run on a pool of width k = `resolve_fanout_width(["km-ocr"])` = 8 (p01: mode `admit`, caps `{"km-ocr": 8}`). ADMITTED calls are bounded to k by a semaphore (eval/tools/cap_demo.py:105). So the dispatcher queue stays near empty and the ledger latency is close to forward time. Every call self-admits through `/acquire`. k and the max admitted in-flight are logged per run.

## 4. VOID (any one voids the whole demonstration; a VOID run is never scored)

1. Frozen tree, P06 or the v2 prompt does not hash to its pin.
2. A run's calls ≠ 85, or its metered calls ≠ 85, or any call's `max_tokens` ≠ the run's cap.
3. A run's `prompt_targets` differ from `pinned-targets.json` (FC-2 VOID 3).
4. The fence-count invariant fails (FC-2 VOID 4).
5. The km-ocr identity at a run's start or end differs from `pins.json` on a compared field or `engine`, or is unreadable.
6. A transport or admission failure escapes the stage.
7. `KM_DISPATCH_URL` unset on a live run.
8. km.toml's bytes change during the run.
9. The gateway ledger does not resolve to `<run-root>/local-only/ledger`.
10. (scorer) The runs are not the six pinned runs in the pinned order, or the log is a rehearsal, or not a live run (`llm` ≠ `live`; a stub dry run is scored only with `--allow-stub` and is never a reading).
11. More than 2 ANSWERED calls in a live run carry no `usage.completion_tokens` (`MAX_USAGE_MISSING`; Fable r1 MINOR-3) — R5 must never read an empty distribution silently. The scorer also reports `n_usage_missing|run` by key.
12. The run is stopped by SIGTERM (the only legal stop). The driver's handler writes `run_log.json` with `void = "stopped by SIGTERM"`, flushes the ledger and exits 3 at once (Fable r1 NIT-2); the scorer refuses it.

**Not a VOID** (Fable r1 MINOR-2): a CONTENT-SHAPED refusal the production stage records and continues past (`image_rejected` / `image_unreadable`, the stage's `content_shaped_reason`). The meter records that call as a row (its `max_tokens`, `error` = the exception class, no usage) and re-raises, so the cap check (VOID 2) still holds and the disposition `refused:<reason>` is counted like any other; `n_call_errors|run` reports how many. Every other exception still escapes the stage and VOIDs (VOID 6).

## 5. What is recorded per figure (local-only)

From the stage: `dclass` (`refused:<reason>` / `withheld:scaffold` / `withheld:furniture` / `accepted`), `target`, `description`. From the `CapMeter`: `max_tokens`, `finish_reason`, `stop_reason`, `completion_tokens` (probe p03), `error` (exception class on a content-shaped refusal, else null), `raw_chars`, `raw_degenerate` = `detect_degenerate(raw output)`, `raw_drift` = `ocr_drift.detect(raw output) is not None`, and the raw output itself (corpus text: local-only only). The token count is the client's thread-local usage block, set at src/km/common/llm.py:1552. The gateway ledger is run-scoped and every record carries `unit` = the figure path (p03).

## 6. Readings (per run; per stratum and overall; counts only)

- **R1 completion.** `finish_reason == "length"` per stratum; `length_A|run`; `length|run`.
- **R2 runaway.** Per member of the closed vocabulary as it applies to the figure call: `refused:degenerate`, `finish_reason == "repetition"`, `stop_reason == "repetition_detected"`, `detect_degenerate` and `ocr_drift.detect` over the RAW output. The first three are PRODUCTION members (`runaway_production_any|run`) and are the only ones K2 reads. The two raw-output detectors are wider than production and are REPORT-ONLY (`runaway_raw_only_any|run(report-only)`, Fable r1 MINOR-1): an executed probe in the review shows the drift detector fires on a near-constant skeleton with an incrementing counter, a shape a long legitimate figure table can take, and the control cannot calibrate it on text it cuts off. `runaway|run|member` keeps every member by key. The stage's own guard is at src/km/ingest/figure_stage.py:237. The figure call's only extra kwarg is the read timeout (src/km/ingest/figure_stage.py:1310-1311): it sends no scheduler repetition parameter, so the two scheduler members are expected 0 and are reported, not relied on.
- **R3 dispositions.** dclass per stratum; transition tables c512a→c512b (noise), c512a→c1024a, c512b→c1024b, c512a→c2048a, c512b→c2048b over all figures (`transitions`), and SPLIT into the CUT SET (figures cut in EITHER control run, `transitions_cut_set`) and the rest (`transitions_not_cut_set`); `dclass_moved|pair`. The chart guard is `withheld:scaffold` and its transitions.
- **R4 cut-but-accepted.** `accepted_and_length|run`.
- **R5 output length.** `completion_tokens` median / p90 / max per stratum and overall (a null usage is counted in `n_usage_missing|run`, never dropped silently); for the figures cut in BOTH control runs: how many are still cut at each arm and their `completion_tokens` distribution (the natural length the packet said was unmeasured).
- **R6 language.** `dlang` per stratum (`fc2_score.label_rows`, the FC-1 production rule).
- **R7 time (REPORT-ONLY, R-113-1).** From the run-scoped gateway ledger: per run `latency_ms` median / p90 / max over all figures, over `length` figures and over the rest; the latency sum; the ledger span. It never enters the rule.

No LLM output is compared with any other text (OI-487): only labels, classes and counts.

## 7. Decision rule (`cap_score.rule`, `eval/tools/cap_score.py:117`)

Per arm, over its two replicates (the control is evaluated too, as the known-worse row):

| Line | Statement |
|---|---|
| **K1 completion** | In BOTH replicates: stratum-A `length` ≤ floor(0.10 × 40) = 4 AND overall `length` ≤ floor(0.10 × 85) = 8. |
| **K2 no new runaway** | In BOTH replicates: figures tripping a PRODUCTION member ≤ the control's maximum over its two runs. The raw detectors do not veto (R2). |
| **K3 dispositions** | Over the figures cut in NEITHER control run only (the cut set is the UNION of the two control runs' `length` figures): mean `refused:*` ≤ control mean + max(2, \|c512a − c512b\|) AND mean `withheld:scaffold` ≤ control mean + max(1, \|c512a − c512b\|). |
| **K4 language** | In BOTH replicates, per stratum: #(dlang = expected; ru for A/B/C, en for D) ≥ min over the control runs − 1. |

**Recommendation**, in this order:
1. control K1 MET → `keep:c512(control-completes)` (nothing for a raise to fix);
2. else the LOWEST candidate with K1–K4 all MET → `flip:<arm>`;
3. else the candidate with K2–K4 MET and mean stratum-A `length` ≤ control mean − 4 with the lowest mean (ties: lower cap) → `improves-not-complete:<arm>`;
4. else `keep:c512(<arm>:<failed lines>;…)` — the failed lines per candidate, K2 with the production member(s) that fired, e.g. `keep:c512(c1024:K2[refused_degenerate];c2048:K1)`.

**Why K3 excludes the cut set (Fable r1 MAJOR-1; union per Fable r2 MINOR-A).** The cut set is every figure cut in EITHER 512 control run: a figure cut in one replicate and complete in the other still had its content hidden in one control run (probe p07: with the intersection, two such figures withheld at both candidates read `keep:c512(c1024:K3;c2048:K3)`; with the union they read `flip:c1024(guard-acted-on-revealed-content n=2)`). On a figure the control cut, the 512 transcription was a truncated body the guards never saw whole (FC-2: every cut figure was `accepted`). A raise can REVEAL content the production guards then act on — an axis ladder completed past 512 is withheld by the chart guard, an absence statement is refused. That is the guard working, not harm, so it never counts against a cap and never routes to `keep`. It is counted instead: `new_nonaccepted_on_cut` per arm (the larger of the two paired control→arm counts of cut-set figures moving into a non-accepted class), and a recommendation in rule 2 or 3 carries it as `(guard-acted-on-revealed-content n=<n>)`, e.g. `flip:c1024(guard-acted-on-revealed-content n=2)`. The owner reads `transitions_cut_set` by key with it. The annotation has no tier (Fable r2 NIT-B): a LARGE n (say a third or more of the cut set) is itself an owner question, whether the newly revealed content the guards withheld is acceptable, and the string is never to be read as an unqualified flip.

**What each string hands the owner (Fable r1 MINOR-4).** Every string is a RECOMMENDATION for the R-118-15 flip question, never a verdict. `flip:<arm>` asks "flip `[ocr].figure_max_tokens` to <cap> for the re-ingest?". `improves-not-complete:<arm>` asks the same flip question, with the per-arm `mean_length_A`, the R5 distribution of the still-cut figures and R7 time beside it, so the owner decides whether a partial gain is worth it before the reset GO. `keep:c512(…)` is the recommendation only when no candidate clears K2–K4, or none improves by the margin; it names what failed.

Time (R7) is reported beside the recommendation and never changes it (R-113-1). The thresholds 0.10, 2, 1, 1, 4 and the usage VOID of 2 are pre-registered CONVENTIONS, not measured noise floors (D-IMPL-253); surviving them is not evidence beyond the counts. **K3's noise term has no statistical power** (Fable r1 MINOR-4 / NIT-3): one control pair gives one difference, so the fixed floors 2 and 1 are what bind in practice; K3 is not "noise-calibrated".

**Computed before any run** (probe p02 on FC-2's frozen v2 rows, sha `78a864a9…` equal to FC-2's `run_log.json` `local_only` key): at 512 the v2 runs read stratum-A `length` 24 and overall 27 in both runs, `accepted_and_length` 27, cut in both runs 27 → K1 NOT MET. So the bar sits strictly between the floor (0) and the known-worse reading (24 / 27); it is reachable iff ≥ 36 of the 40 stratum-A figures finish naturally under the candidate cap, which is the unmeasured quantity this run measures.

**Constructed tables** (pinned by `tests/unit/eval_tools/test_cap_score.py`): cap has no effect → `keep:c512(c1024:K1;c2048:K1)`; a candidate completes → `flip:` the lowest such; only 2048 completes → `flip:c2048`; completes but loops in production (`refused:degenerate`, `finish_reason` repetition) → K2 NOT MET and the string names the member; raw detectors only → K2 MET, reported; refusals or chart-guard withholds rise OFF the cut set → K3 NOT MET; two formerly-cut figures newly withheld by the chart guard → `flip:c1024(guard-acted-on-revealed-content n=2)`, never `keep`; the same two withholds off the cut set → `keep:c512(c1024:K3;c2048:K3)`; description language moves → K4 NOT MET; partial improvement → `improves-not-complete`; control already completes → `keep:c512(control-completes)`.

## 8. Procedure

1. **Rehearsal (D-IMPL-285).** `cap_demo.py --llm live --rehearse`: one real km-ocr call per ARM (v2c512r, v2c1024r, v2c2048r) on the SYNTHETIC Russian page and figure of `fc2_demo.synthetic_rows` — no sample image. Records each arm's target, class, finish_reason, `completion_tokens`, runaway flags and dlang, plus the identity pair. Its `completion_tokens` must be non-null (proves the usage read live).
2. **The run.** After the `cap-prereg` tag and the controller's go, from the main checkout:
   `setsid nohup .venv/bin/python eval/tools/cap_demo.py --run-root R --llm live --pidfile R.pid > R.out 2>&1 &`
   The driver writes its own pid first; the only legal stop is `kill -TERM $(cat R.pid)`, which VOIDs the demonstration (VOID 12); poll in the foreground in ≤ 9-minute loops.
3. **Expected wall time.** FC-2's 512 runs took 373–497 s each (`eval/reports/session-118/w9b/fc2/run/run_log.json` `wall_s`). Worst case assumes all 27 cut figures run to the cap: ≈ 7 min (512) + 10 min (1024) + 17 min (2048) per replicate set, ≈ 70 min for six runs; the realistic figure is lower if natural lengths sit below the cap.
4. **Score.** `cap_score.py --run-root R` (counts only) → `score.json`.
5. **Committed:** `run_log.json` (operational facts only), `score.json`; per-figure rows, raw outputs and the ledger stay under `R/local-only/` with the `figures.jsonl` sha in `run_log.json`. The per-run throwaway trees are deleted by `fc2_demo.run_one`.
6. **Review and relay.** The controller dispatches the Fable reading review and relays numbers after it (R-115-2).

## 9. What a reading does NOT say

- Only these 85 figures, only this serve, only the v2 prompt; nothing about es/zh pages (none in the sample).
- Completion is `finish_reason`, not transcription quality: a figure that stops naturally may still be wrong, and a longer transcription is not shown to be more useful for retrieval or claims.
- The ledger time is client-recorded: its clock starts before the /acquire call (src/km/common/llm.py:1242). With admitted concurrency held at k it approximates forward time under an 8-way batch, not single-request latency, and it is cost context only.
- The stage's runaway guard sees only the PARSED transcription; R2's raw-output detectors are wider but are not production behaviour.
