# kmeval HTTP API contract (v1)

This contract is controller-owned. The P5 API lane implements it and the UI lane consumes it. A change needs a controller
edit of this file first.

General rules:
- All routes sit under `/api` and use JSON.
- Auth is a session cookie set by `POST /api/login {password}`. `/healthz` is the only route open without it.
- Times are epoch seconds. Unless a field says otherwise, numbers are raw values; the UI formats them using the
  registry's `fmt`.

## Registry
`GET /api/registry` returns `{suites: {extract|generate|adjudication: SuiteDef}, languages: ["en","ru","zh"]}`. SuiteDef
comes from `kmeval/registry.py`, rendered as JSON.

## Packs
- `GET /api/packs` returns `[{pack_id, suite, version, km_sha, counts, deviations, budget_output_tokens, calibration, judge,
  installed_at, default}]`; `default` marks the pack a new run of its suite uses (the highest version).
- `GET /api/packs/{pack_id}` returns the full MANIFEST.

## Preflight
`POST /api/preflight {endpoint_url, candidate_model, api_key}` returns a PreflightReport:

```
{root, max_model_len, checks: [{id, label, status: ok|warn|fail|unknown, detail, blocks: [suite]}],
 proposed_deviations: [Deviation], item_width?: 1|2}
```

The key is used for this call only and is not stored. This is THE canonical preflight record
(`kmeval.preflight.PreflightRecord`, v1.2): the UI sends it back as `POST /api/runs` `preflight`, the API stores it
as is (unknown keys dropped; an invalid record is a 422), and the runner reads the candidate identity (`root`,
`max_model_len`) and `item_width` (items a worker runs at once, default 1) from it. `proposed_deviations` are
NOT copied into the run's deviations: the runner writes the APPLIED per-run rows (D3, D9) when it prepares the
run, so a results page shows one D9 record.

**Reasoning profile (OI-799).** The record carries `reasoning` (when the profile resolved):
`{source: "km.common.reasoning", aliases: {<production alias>: {profile, digest}}, profiles: {<name>: {digest,
fields}}}` — the profile km's one-place table gives each production alias under the frozen snapshot, and every
thinking switch the preflight sent was rendered from it. The `reasoning_profile` check (second, after `models`) is
`ok` with the per-alias names and digests, or `fail` blocking every suite when the profile cannot be resolved (the
pinned km tree has no `km.common.reasoning`, the snapshot is unreadable, or its `[llm.reasoning]` is malformed); the
checks that need a profile are then `unknown` ("not sent"). When the aliases use more than one off/on switch, the
thinking legs run once per switch, with ids `thinking_false@<profile>` / `thinking_true@<profile>`. The runner
re-resolves the profile from the run's own km.toml, FAILS the run before anything is spawned when it cannot be
resolved or when the stored record's `reasoning` names other digests, records it in the run dir's `run.json`
(`reasoning`), and on resume fails a run whose profile changed.

## Runs
- `POST /api/runs` creates a run. Body:

  ```
  {model_name, quantization, endpoint_url, candidate_model, api_key, suites: [..], concurrency?, preflight?}
  ```

  It returns `{id}` with status `queued`. The key is written to a mode-600 file readable only by the `kmeval`
  service user (the API and the runner run as it), and only `key_ref` is kept.
- `GET /api/runs?saved=0|1&q=` lists runs: `[RunSummary]`.
- `GET /api/runs/{id}` returns `RunDetail` (RunSummary plus preflight, deviations, `scorings: [{id, judge_id, scorer_version,
  created_at, current}]`).
- `GET /api/runs/{id}/progress` returns the following. It is polled every 2 s while status ∈ {queued, running, paused,
  scoring}.

  ```
  {status, suites: {suite: {status: pending|running|done|failed|skipped,
                            stage: preflight|generate|score|judge|summarise|done,
                            done, total, out_tokens, plan_tokens, issues: {issue_id: count},
                            last_error?}},
   elapsed_s, log_tail: [str]}
  ```

  Run status flow (v1.2): `queued -> running` (a suite generates) `-> scoring` (that suite is scored in its own
  process) `-> running` (next suite) … `-> complete | paused | cancelled | failed`. Stages per suite: generate ->
  score -> judge (judged suites) -> summarise -> done; `issues` holds the scoring's counts once the suite is scored.
  `elapsed_s` stops at `finished_at` (set on complete, paused, failed, cancelled; cleared on resume). `log_tail`
  lists calls with an error, HTTP >= 400, a native `repetition_detected` stop, or a finish other than `stop`
  (the adjudication 1-token probe excepted: it ends on `length` by design).
- `POST /api/runs/{id}/pause`, `/resume`, `/cancel`.
- `POST /api/runs/{id}/save {name, description}`. The description may be at most 100 words, otherwise the server returns 422
  with `{detail}`.
- `DELETE /api/runs/{id}` deletes the run's rows, its key file and its run directory (item scratch, logs, gateway
  ledger). It is refused (409) while the run is `running` / `scoring` and while any worker or scoring process of
  the run is still alive (pause / cancel are honoured between items).
- `POST /api/runs/{id}/rescore` creates a new scoring with the current judge and scorer and returns `{scoring_id}`.

RunSummary:

```
{id, created_at, status, model_name, quantization, candidate_model, suites, pack_ids, km_sha, saved, name, description,
 headline: {suite: {value, ci_lo, ci_hi, disqualified: bool}} | null}
```

## Results
`GET /api/runs/{id}/results?scoring=<id|current>` returns:

```
{scoring: {id, judge_id, judge_locality, scorer_version, judge_canary: {suite: {acc, lo, hi, n, reliable,
                                   unanswered, asked, short_kinds}},   # v1.6
           judge_drift: {suite: n}},       # v1.2: n served models other than the judge id answered
 suites: {suite: {
    headline: {value, ci_lo, ci_hi, mdd?, noise_floor?, noise_floor_provisional?},
    disqualifiers: [issue_id],
    metrics: {metric_id: {en|ru|zh|all: {value, ci_lo, ci_hi, n}}},
    issues: [{issue_id, severity, count, rates: {en,ru,zh,all}, examples: [unit_id]}],
    trust: {en|ru|zh: "human-gold"|"silver"|"synthetic"|"mixed"},   # the pack MANIFEST `trust`, else derived
    deviations: [Deviation],
    units: {en|ru|zh|all: {judged, total}} | null}}}               # v1.6: null = a suite without a judge
```

`GET /api/runs/{id}/items?suite=&language=&topic=&family=&issue=&page=` returns a page of
`[{unit_id, item_id, language, topic, family, score, issues: [id]}]`.

`GET /api/runs/{id}/items/{suite}/{unit_id}` returns:

```
{input: {...}, calls: [{step, seq, request, response, usage, finish_reason}], delivered: {...}, judge: {...},
 metrics: {...}, score}
```

Corpus text appears here; it is served on the LAN only.

## Compare
`GET /api/compare?runs=a,b[,c]&reference=a` returns:

```
{reference, runs: [RunSummary],
 refused?: {reason},                      # pack/km_sha/scoring mismatch or an unreliable judge
 suites: {suite: {
    verdicts: [{run, vs: reference, verdict: better|worse|no_difference|disqualified,
                delta, ci_lo, ci_hi, noise_floor, mdd, sentence,
                by_language: {en|ru|zh: {verdict, delta, ci_lo, ci_hi, noise_floor, mdd, sentence}},
                judged, units}],        # v1.6 (also per language); null for a suite without a judge
    metrics: {metric_id: {lang: [{run, value, ci_lo, ci_hi, best: bool, sig_vs_ref: bool}]}},
    issues_diff: [{issue_id, severity, per_run: [{run, count, rate}], change: new|gone|worse|better|same}],
    items: [{unit_id, language, per_run: [{run, score}], spread}]   # sorted by spread, top 50
 }}}
```

The `sentence` field holds the plain-language verdict line, written by the server so its wording is consistent. Example:
"Model A is better for km-generate: +7.4 [3.1, 11.8] Answer Quality; noise floor 2.0; MDD 5.5."
The numbers in it are printed exactly as the UI formats them: `score100` values are already 0–100 and print
unscaled (C2); `pct` fractions print as percentage points. `by_language` (v1.2, DESIGN §8.4) carries the same verdict
per language both runs scored, using the per-language calibration ("… for km-generate in Russian: …").

## Storage conventions the API relies on (set when lane L4s merged)
- **Reserved `run_metrics` ids** start with `_`. The API never lists them as metrics. It reads them to build these fields:
  - `_judge_canary`: `scoring.judge_canary[suite]`;
  - `_judge_canary_unanswered` and `_judge_canary_unanswered:<defect>`: its `unanswered`, `asked`, `short_kinds` (v1.6);
  - `_disq:<ISSUE>`: `disqualifiers`;
  - `_noise_floor` and `_mdd`: `headline.noise_floor` and `headline.mdd`.
- **Combined fields.** One scoring can cover several suites, so `scorings.scorer_version` and `judge_prompt_sha` are
  `suite=value;…` maps. Read them with `kmeval.scoring.core.parse_suite_map`.
- **Calibration** (pack MANIFEST `calibration`):
  - `noise_floor` and `mdd` are either a number or `{lang: number | {value, lo, hi}}`, in raw headline units;
  - `issue_thresholds` is `{issue_id: count | {count?, rate?, severity?}}`.
- **Compare.** Suites refused individually are left out of `suites`. The top-level `refused.reason` joins every reason.
  A suite whose scoring recorded a judge identity drift (`_judge_drift`) is refused (re-score first).
- **Scorer reserved rows.** A suite scorer may define `reserved_rows(units)`; the scoring driver writes its rows
  (`_`-prefixed ids, e.g. adjudication's `_conf_hist*`) inside `score_run`'s transaction.
- **Issue rates** exclude canary units (`metrics.canary`) from their denominators. X-THINK and G-BUDGET count one
  hit per affected item.
- **Call steps.** The runner classifies each call into one of: extract, extract-repair, extract-relations (the
  unit-indexed extraction's relation step), relation-check (whether the passage states each relation; only with
  `[extraction].relation_check` on), support-judge, adj-pass1, adj-verifier, adj-hypernym (the graph link stage's three questions), compose-point,
  compose-synth, compose-regen (the conversation turn's draft and its second try), title (the conversation's title), keywords,
  translate, router, map, unknown. Runs made before 2026-12-22 also hold adj-probe.

## v1.1 amendments (controller, after lane L5-ui; answers to the UI's questions C1–C9)
- **C1.** `POST /api/runs` accepts `run_anyway: [suite]`. It lists the suites the preflight blocked that the user chose to
  run anyway, and each one is stored in the run's deviations as `{"id": "RUN-ANYWAY", "suite": …}`.
- **C2.** Units, confirmed:
  - `score100` values are already on a 0–100 scale;
  - `pct` and `ratio` values are 0–1 fractions;
  - `utility` is the raw mean per pair, from −10 to +1;
  - `count` values are integers;
  - `noise_floor` and `mdd` are in the headline metric's raw units.
- **C3.** Run letters A, B and C follow the order of the `runs` query parameter. The reference run is always A, and the UI
  sends it first.
- **C4.** The UI computes the best cell from the registry direction. The server's `best` is advisory and identical.
- **C5.** `GET /api/runs/{id}/items` takes `page` (1-based) and `page_size` (default 25, maximum 200). It returns
  `{items: [...], total, page, page_size}`.
- **C6.** Words are counted by splitting on whitespace (`len(text.split())`) on both client and server.
- **C7.** Progress per suite also carries `status: pending|running|done|failed|skipped`.
- **C8.** `GET /api/runs` is unpaged in v1.
- **C9.** `trust` can take the values `human-gold`, `silver`, `synthetic` and `mixed`.

## v1.2 amendments (lane FIX1, after the Fable code review p1)
- Compare verdicts carry `by_language`; the verdict sentence prints score100 unscaled (C2).
- The preflight record is canonical (see Preflight); the run status flow includes `scoring`; delete removes the run
  directory and waits for live runner processes; results carry `scoring.judge_drift`; `trust` comes from the pack.
- `output_tokens` is the suite TOTAL in every suite (the per-item value stays in the unit metrics).
- New adjudication issue `A-FM-NS` (major): claim-bearing false merges on NON-signal pairs. `A-FM` (critical,
  disqualifying) fires on SIGNAL pairs only (DESIGN §5.3, cert rule 1a).
- Judge environment (scoring processes): `KMEVAL_JUDGE_BASE_URL`, `KMEVAL_JUDGE_API_KEY` | `KMEVAL_JUDGE_KEY_FILE`,
  `KMEVAL_JUDGE_ALIAS` (default `km-verify`), `KMEVAL_JUDGE_CONCURRENCY`; the judge cache key includes the pack id.
  Optional, for a judge that is not Claude: `KMEVAL_JUDGE_TEMPERATURE` (unset = no temperature is sent) and
  `KMEVAL_JUDGE_THINKING_TOKENS` (default 16000, added to each request's visible-answer limit).

## v1.3 amendments (UI review fixes, after the Fable UI review of P5)
- **RUN-ANYWAY rows carry words (B1).** Each row is `{id: "RUN-ANYWAY", suite, title, reason}`. The title is "Ran
  <endpoint> although the preflight blocked it". The reason names the failed preflight checks that blocked the suite,
  when the stored preflight has them. The UI sends `run_anyway` for every blocked suite the user ticked. It renders an
  older row with no title from its `suite`.
- **The run error is exposed (M3).** `GET /api/runs/{id}` (RunDetail) and `GET /api/runs/{id}/progress` both carry a
  top-level `error: str | null`, which is the runner-written `runs.error` (prepare failure, worker exit, scoring
  exit). When a worker or scoring process fails, the runner also writes the same text to that suite's
  `progress.suites[suite].last_error`, with `status: failed`.
- **`sig_vs_ref` is three-valued (M4).** On a candidate cell, `true` / `false` means a paired test was made and its
  95% CI excludes / includes 0. `null` means no paired test was made: the cell has no value, or the metric has no
  per-unit basis (pooled rates, totals, counts). The reference's own cells stay `false`. The compare route sets the
  `null`s after `kmeval.compare.compare` returns, using that module's own per-unit rule, so `compare()` itself still
  returns `False` for both cases. The UI greys only `false` cells and marks `null` cells "not tested per item".
- **UI only, no server change:** per-suite `status` drives the live panels (M2); `scoring.judge_drift` is rendered
  (M5); `by_language` verdicts appear in the verdict card (M6); `trust: synthetic` is labelled (m1); the item list and
  the item drawer pass the selected `scoring` (m7). The item `issue` filter still matches only the ≤ 20 example units
  per issue, so the UI labels that button "Example items with this issue" (m5).
- **Live updates poll; there is no SSE (m11).** The SPA polls `progress` every 2 s while a run is active. DESIGN §9.3
  names SSE with a polling fallback, so this is a recorded deviation: polling is enough for one admin on a LAN.
## v1.4 amendments (P6 calibration, session 139)
- Compare verdicts (overall and each `by_language` entry) carry `calibrated: bool`. A pack whose MANIFEST calibration sets
  `by_language_calibrated: false` gives `calibrated: false` on every per-language verdict, and the sentence ends
  "Per-language reading: indicative only (not calibrated)."
- A pack calibration may carry `detects_at` (the smallest planted known-worse headline drop the calibration showed
  detected, raw headline units). A `no_difference` overall sentence then ends "Calibration: a planted drop of about X is
  detected."
- Compare refuses scorings made under different pack calibrations (`_calib_sha`), T-CORRUPT test-only runs, and runs
  measured under different settings (deviation keys of the suite, e.g. `extraction.passes_max: 2 vs 3`).
- New reserved rows: `_calib_sha`, `_lang_uncalibrated`, `_detects_at`.
- `noise_floor_provisional: true` (session 147): the floor was measured on an earlier pack's runs. It still guards the
  verdict; every sentence that rests on it (overall and per language) says that it is provisional, and
  `headline` and each such verdict carry `noise_floor_provisional: true`. Reserved row `_noise_floor_provisional`.
## v1.5 amendments (parallel runs, session 140)
- **Runs on different serves run in parallel.** The runner drives each run in its own thread. Two runs share a serve key
  when their candidate URLs have the same host and port (case-folded host; a missing port is the scheme default; the path
  is ignored) AND the same candidate model name (`kmeval.runner.common.serve_key`). Same-key runs run one at a time in
  creation order; every other pair runs at once (owner, session 140: only same host:port + same model would compete on
  the inference side). The judge (`km-verify`) is shared by every scoring process.
- `GET /api/runs/{id}/progress` carries `queued_behind: {id, model_name, name, status} | null`. It is set while the run
  is `queued` and another run holds its key (running / scoring, or queued earlier), so the UI can say what it waits for.
## v1.6 amendments (the judge's missing answers)
- A judge canary without a judgement (refused, cut off, schema failed) is not in `acc` / `n`; it is counted in
  `judge_canary[suite].unanswered`, of `asked`. `reliable` needs the Wilson bound AND at least 90 % of all canaries AND at
  least half of each planted-defect kind judged (`kmeval.judge.canary`); `short_kinds` names the kinds below half.
  A scoring stored before v1.6 has no count: `unanswered` and `asked` are null and `reliable` reads as it did, because
  unanswered canaries were counted as wrong then.
- `suites.<suite>.units` gives, per language and `all`, the units with a score of all units of the suite (a failed or empty
  delivery scores 0 without a judge call and counts as judged). Each compare verdict carries `judged` / `units` and its
  sentence ends "Judged X of Y units."; when the same units have no judgement in both runs it says so. Units missing on one side only still refuse the suite.
- Compare refuses a judged suite when a run's judge identity was not read (`judge_id` null), on either side or on both.
- New reserved rows: `_judge_canary_unanswered`, `_judge_canary_unanswered:<defect>` (value = missing, n = asked).

## v1.6 amendments (2026-12-22, lane kmeval2)
- `GET /api/packs` rows also carry `also_km_shas`: later AgentKM versions under which the pack was shown to be unchanged.
  The manifest carries them too, with `suite_fingerprint` `{version, sha, parts, files}`
  and `kept` `[{pin, files, read}]` (what had changed behind the suite, who read it and what was found).
- `POST /api/runs` runs a pack only on a server whose AgentKM is the pack's `km_sha` or one of `also_km_shas`. Its 422 names
  each ticked suite that has no such pack. The run's `km_sha` is the installed AgentKM.
- Compare refuses per suite, not as a whole, when the runs' `km_sha` differ: unless they share the pack id and the stored
  suite fingerprint. A run made before the fingerprint existed is refused, and the reason names it.
- Progress per suite also carries `calls_uncounted`: answered calls whose serve reported no token count. The metric
  `output_tokens` is null when one call of the suite has none.
- The issue A-FM is `major`: shown for a look, no disqualifier by itself.
