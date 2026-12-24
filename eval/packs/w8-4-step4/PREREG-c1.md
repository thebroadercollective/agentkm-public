# W8-4 step 4, row 2 — C1 EXTRACT BATCHING: PRE-REGISTRATION

**Rev 1 — PINNED 2026-09-21 (session 101, after `base-r2`, before `c1-b8` is read).**

pinned_tag: w8-4-pin-c1-prereg

**Pinned** by the annotated tag named on the line above; this file's sha256 at the pin is carried in the tag
message and in `eval/packs/w8-4-step4/PINS.md` (a file cannot carry its own sha), and is the `--prereg-sha` the
reader is given. From this point every correction is BY CITATION in the run record. [Rev 1 DRAFT header, kept for
the record: "2026-09-20, session 101, lane Q. UNPINNED DRAFT."] Written BEFORE any arm has run and
before any number from any arm exists. Forks the shape of `eval/packs/ocr-bakeoff/PREREG-oi11.md`
and fills the standing template `eval/packs/ocr-bakeoff/PREREG-template.md` (numbering §1 questions,
§2 standing rules, §3 packs, §4 arms + serve identity, §5 bars with (a)–(d), §5.7 verdict rule and
§5.7b the gated set, §7 what is written to the DB, §8 choreography, §9 OPEN, §10 what this does not
decide). Governing plan row: `docs/plans/wave-8/w8-4-session-100-step4-plan.md` row 2 (§2.3, §3
C1-1…C1-5).

> **UNPINNED gates nothing.** Until this file is pinned by an annotated tag and its sha256 recorded,
> every bar below is REPORT-ONLY, and the reader enforces that mechanically: `paired_wall.py` emits
> a verdict token only when `--prereg` + `--prereg-sha` name a file whose sha256 matches
> (`scripts/w8-4-step4/readers/paired_wall.py:20`). A `PASS` printed on an unpinned bar is not a
> reading (OI-386).

---

## 1. The questions, deliberately separate

**A.** On the NEW single tensor-parallel `km-extract-1` engine at dispatcher cap 16, does raising
`[extraction].batch_chunks_max` from the shipped 4 (`km.toml:986`) to 8 reduce the per-document
extract wall?

**B.** Does it do so without breaking the extraction contract — i.e. without pushing any document
below the shipped Gate C `json_validity` floor it cleared at batch 4?

They are separate because A can succeed while B fails, and B is the reason the key is 4 today: at 8
chunks under a fixed 8,192-token cap, 69 % of 8-chunk batches truncated into a JSON cliff
(`km.toml:986` carries that history in its own comment). **A win on A does not discharge B.**

Two further readings ride this row and are **not** questions this run answers with a verdict:
OI-155 (latency by concurrency at the admitted 16-wide regime) and C1-3 (within-engine replicate
spread). Both are REPORT-ONLY, §5.3 and §5.4.

**Owner ruling D3.5 of session 101: the `decode_bench` re-derivation (C1-4) is DROPPED.** Nothing is
pre-registered for it here and nothing is written for it.

## 2. Standing rules, carried from `PREREG-e6.md` §0 / `PREREG-oi11.md` §2

Carried UNCHANGED, and named rather than restated: LiteLLM stable names only and never a direct vLLM
call; probe by family before planning work against an endpoint; every gateway measurement busts the
response cache (OI-57); admission through `km-dispatch` `/acquire` with the per-ENGINE cap; the
production code path only (no re-implementation of a shipped rule in an instrument); empty
denominators are `None`, never `0.0`; **byte parity is an INVALID gate** (OI-69) — and since OI-434
there is one extract engine, so the cross-endpoint arm of that comparison does not exist at all;
partial legs are **VOID**, not a pass and not a fail.

Added for this row:

* **A re-serve mid-window VOIDS the arm.** The weights root read through `km.common.serving` before
  and after each arm must be equal and must equal the certified root; an unreadable or moved root is
  a VOID (plan §2.0(2a)). The serve BUILD marker (the chat `system_fingerprint`) is recorded once per
  arm and is NOT a VOID condition (plan §2.0(2b)).
* **A tracked-file edit during a draining arm voids that arm** (the P9 drift guard).
* **Nothing here moves a lever.** These are measurements; no `km.toml` key changes on a reading
  alone (D-IMPL-297).

## 3. The population — pinned BEFORE any arm

The **main subset, n = 24**, sha256
`1e6e6d15700fa3da88ed4a1e7448f6857b817365f83e34e1aed67225dd973ce8`, drawn by the committed producer
`eval/reports/session-100/step4-plan/probes/subset_pins.py` (seeded stratified draw over the frozen
E-final census, the census-max contradict document excluded by rule). Lane Q reproduced both pin
shas from that producer at this writing: `eval/reports/session-101/lane-q/probes/QA1-c3b-population.txt`.

Composition, as the producer prints it: `html` 13 / `standard` 3 / `techdoc` 3 / one each `chat`,
`code`, `other`, `paper`, `spreadsheet`; ru 10 / en 7 / unlabelled 7.

**The scored population is the INTERSECTION of the two arms' documents**, keyed by **sha256** — each
arm runs on a freshly created EMPTY database, so `doc_id` is minted anew per arm and cannot pair
(plan §2.2). The reader publishes both one-sided exclusion lists, and a document missing a stage is
excluded rather than entered as a zero. **If the intersection is below 24, the critical value is
recomputed at the OBSERVED n by the same exact routine** (§5.1) — the rule is pinned, the number is
not assumed.

## 4. The arms, and the serve identity attestation

| arm | lever | role |
|---|---|---|
| `base-r1` | shipped `batch_chunks_max = 4` | the baseline, and the Gate C reference |
| `base-r2` | shipped | the replicate, for C1-3 and for the minimum detectable shift |
| `c1-b8` | `batch_chunks_max = 8` | the candidate |
| `c1-b1` | `batch_chunks_max = 1` | the C1-1 (d) KNOWN-WORSE leg, run BEFORE the scored legs |

Before the FIRST leg of any arm, the five serve assertions of plan §2.0 run and are committed:
dispatcher `/status` (phase `ingestion`, `km-extract-1` present at cap 16 on `gpu-host-gpu-ab`,
`km-extract-2` absent); the weights root snapshot (2a); the serve build marker (2b); the engine's
`--max-num-seqs 16` / `--tensor-parallel-size 2` startup line; and a **checkable-answer probe**
(session-97 lesson: a 200 on "Reply OK" certified a serve that was silently running an FP8 KV-cache
quantization). A missing or failed assertion means the arm does not start.

## 5. The bars

### 5.1 `paired_extract_wall` — **the verdict-bearing bar** (question A)

**The reading.** The per-document paired difference `c1-b8 − base-r1` of the `extract` stage wall in
ms (summed `finished_at − started_at` over that document's extract jobs), over the population of §3.
The test is the **exact two-sided Wilcoxon signed-rank** at α = 0.05 (0.025 per tail), rejecting when
`T_min ≤ critical`. At n = 24 the exact critical is **T⁻ ≤ 81**, `P(T ≤ 81) = 0.02453` and
`P(T ≤ 82) = 0.02632` — quoted BY KEY from the plan's independently committed probe
`eval/reports/session-100/step4-plan/probes/R13-critical-values.txt`, and recomputed by this row's
reader (a unit test asserts the two agree). The companion exact two-sided **sign test** rejects at
**18** of 24 same-sign (`P = 0.0227`; 17 gives 0.0639), also from R13. **The SUM of the wall is
REPORT-ONLY** — one document can carry it.

**Pre-registered direction:** `candidate-faster`. A rejection whose sign is the other way is recorded
as `EFFECT-WRONG-DIRECTION`, never as a pass.

**The minimum detectable paired shift.** The critical value says when a shift is detectable; it does
not say how big a shift has to be under this engine's own noise. That half is **computed by the
committed script before `c1-b8` is read and after the two replicate legs**, and is defined here in
advance:

> Let `d_i` be the per-document paired difference `base-r1 − base-r2` (a sample of the paired noise
> under a true null). The **minimum detectable paired shift** is the smallest constant `|δ|` such
> that the exact Wilcoxon signed-rank on `{d_i ± |δ|}` attains `T_min ≤ critical` at that n.
> **BOTH SIGNS are computed** and the one in the PRE-REGISTERED direction
> (`candidate-faster`, i.e. a negative shift) is the figure this bar uses; under asymmetric
> replicate noise the two differ (round-1 MINOR-2).

It is a statement about THIS replicate noise sample — not a power calculation and not a bound. It is
computed by `minimum_detectable_shift` at `scripts/w8-4-step4/readers/_common.py:252` and is emitted into the C1 reader's output
with the replicate arms named and the value also expressed as a fraction of the replicate baseline
median. **The number is filled in by the script and this file is pinned at that moment**, with the
script's sha256 and the run root recorded in §9. **The ordering has a mechanical form, not merely a
disciplinary one** (round-1 MINOR-2): the pre-pin runline is
`paired_wall.py --mds-only --baseline <base-r1> --replicates <base-r1> <base-r2>`, which reads NO
candidate arm at all: passing `--candidate` together with `--mds-only` is an **argparse error,
exit 2, with no output file written** — the candidate is refused, never silently ignored. The `c1-b8` reading is a separate,
later invocation.

**FILLED AT THE PIN (2026-09-21, the `--mds-only` run root `eval/reports/session-101/w8-4/step4/readout/c1-mds.json`,
`generated_at_utc` `2026-09-21T07:25:16Z`, arm records `eval/reports/session-101/w8-4/step4/arms/base-r1` and `…/base-r2`, both
EXIT 0 on the pinned worktree commit `87cb9a84`; no candidate arm read — `c1-b8` was launched at 07:24:35Z and its
record is not copied into main until after this pin):**

| key (`minimum_detectable_shift.*`) | value |
|---|---|
| `n` / `replicate_n_paired` | 24 / 24 |
| `critical_T` | 81 |
| `delta_ms_for_direction` (`candidate-faster`, the figure THIS bar uses) | **166861 ms** |
| `delta_ms_negative` | 166861 ms |
| `delta_ms` (the positive sign) | 1169268 ms |
| `replicate_baseline_median_ms` | 2359429.5 ms |
| `delta_as_fraction_of_median` | 0.0707 |
| `monotone_above` | True |

The two signs differ by a factor of seven: `base-r2` ran systematically SLOWER than `base-r1` (`wall_clock_s` 5328 vs
4928, `arm-summary.json`), so the replicate noise sample is not centred on zero and a candidate-faster shift is
detectable at a far smaller magnitude than a candidate-slower one. That asymmetry is a property of this noise sample
(the plan's §5.1 caveat) and is recorded, not corrected. Scripts at the pin: `paired_wall.py` sha256
`0f2d7b873171ede0378d292c22c04129ca473dd98516527d039087012996ec16`, `_common.py` sha256
`74512eb342f9c20957695e0ec87ba06937376bf2a9345ed75076ce0055c0b53e` (main at `94dd77e3`).

**(d) EXECUTED before the pin** (`eval/reports/session-101/w8-4/step4/readout/c1-known-worse-b1-vs-r1.json`,
`c1-b1` as candidate against `base-r1`, `--direction candidate-slower`, report-only by construction — no PREREG named):
`wilcoxon.T_plus` 255, `T_minus` **45** ≤ critical 81, `p_two_sided_exact` 0.00178;
`sign_test.positive` 19 of 24 (k = 19 ≥ 18), `p_two_sided_exact` 0.00661.
The known-worse arm IS separated in the slower direction, so this bar is NOT broken and row 2 stays gated.

**Construct notes.**
* **(a) What moves it:** the time the engine spends producing this document's extractions at the
  batch size under test.
* **(b) What else moves it:** co-resident OCR load on both GPUs (a TP2 engine now has a rank beside
  `km-ocr-dots` on gpu-a and a rank beside `km-ocr` on gpu-b); the document's chunk count and
  language; queue admission and the dispatcher cap; replicate variance; a re-serve mid-arm (VOID, §2);
  the number of saturation passes the document takes, which batch size can itself move.
* **(c) Ceiling/floor, computed:** the exact critical `T⁻ = 81` at n = 24 (R13, recomputed) plus the
  minimum detectable shift above, computed from the arms' REAL emissions by the committed script.
  ⚠ **No same-way count is quoted**: Rev 2 of the plan's "≥ 19 of 24 must move the same way" was
  wrong for both tests — twelve opposite-sign documents carrying the twelve smallest magnitudes
  (1+…+12 = 78 ≤ 81) still reject, so the same-way floor is 12, not 19.
* **(d) Known-worse, EXECUTED before the scored legs:** the `c1-b1` arm (one chunk per request)
  against `base-r1`. One chunk in its own prompt is unambiguously slower per document than four in
  one shared prompt. **If the paired reading does not separate `c1-b1` from `base-r1` in the slower
  direction, this bar is broken and row 2 is REPORT-ONLY** — that disposition is pre-registered here,
  not decided after the fact.

### 5.2 `json_validity` — Gate C, the **SAFETY** bar, zero tolerance (question B)

**The rule, stated as the bar text:**

> `c1-b8` is REJECTED if ANY document's doc-level `json_validity` falls below **0.98** while the
> SAME document (paired by sha256) cleared 0.98 in `base-r1`.

The floor is the shipped constant `gate_json_validity_min` at `src/km/claims/extract.py:210`; the
soft class is `gate_json_validity_hard_min` at `src/km/claims/extract.py:219`.
The Gate C compare reads the first of those two in `src/km/claims/extract.py`; the line number is
deliberately not cited, because that part of the file moves between merges.
The per-pass counter is persisted into
`km.extraction_passes` by the insert `_EXT_PASS_SQL` (`src/km/claims/extract.py`); the column
was added by `migrations/0021_extraction_passes_truncation_telemetry.sql:11`.

**The doc-level value is produced by the SHIPPED aggregator, called — never re-implemented.** The
reader imports `_aggregate_doc_counters` (`src/km/claims/extract.py:2186`) and hands it the per-pass
rows. Its rule has two branches and BOTH bind here:

1. with at least one valid pass, the value is the MEDIAN over the valid passes
   (`src/km/claims/extract.py:2233`);
2. **with NO valid pass — every pass truncated or unparseable — it falls back to the INVALID
   passes' median** so the EXTRACT_JSON signal survives and the document still quarantines
   (`src/km/claims/extract.py:2201`, with the reason stated at `src/km/claims/extract.py:2196`).

⚠ **Branch 2 is question B's OWN known-worse.** Rev 1 of this file said "a document with no valid
passes carries a `null` median and enters neither class", and the reader filed it `unreadable`. The
8-chunk JSON cliff would then have read `n_rejections: 0`. Round-1 MAJOR-2 of the lane review caught
it; the contract is now PER-PASS rows and the rule text is:

> **a candidate document with no valid pass is judged by the shipped fallback (the invalid passes'
> median) and IS a rejection when it falls below 0.98 while the baseline cleared it.**

A document with **no `km.extraction_passes` rows at all** on either side — a single-passed document
writes none — `_write_saturation_passes` returns early when there is no run id (`src/km/claims/extract.py`) — is listed by
sha under `no_pass_rows_VOID` and is a **VOID condition for that pair**. It is never read as a clean
1.0 (which is what the shipped aggregator returns on an empty input) and never silently absent. A
per-pass row whose `json_validity` is NULL is excluded from the aggregation and listed by pass
number, for the same reason.

**The NON-MODEL enforcing mechanism** (required of every zero-tolerance rule) is that per-pass
insert: the counter is written by shipped production code on the extraction path. No prompt, no
judge and no instrument computes it, and the reader `scripts/w8-4-step4/readers/gate_c.py:1` only
compares what production wrote, through production's own aggregator.

Reported separately and NOT rejections: regressions that do not cross the floor; documents already
under the floor in `base-r1`; `no_pass_rows_VOID` pairs.

**Construct notes.** (a) the fraction of chunks sent to the model whose EXTRACT_JSON validated, per
pass. (b) prompt version; the served window; a length overflow (which bisects); the guided-JSON
grammar — batch size is the thing under test. (c) floor 0.0, ceiling 1.0, bar 0.98, soft class 0.50:
shipped constants, computed rather than chosen. (d) the historical known-worse is exactly why the
shipped key is 4 — the 8-chunk JSON cliff recorded at `km.toml:986`; `c1-b8` re-runs that condition
with a bigger token budget, which is the whole question.

### 5.3 `replicate_spread` — **REPORT-ONLY**

`base-r1` vs `base-r2`, within one engine. Two points bound nothing and supply no failing case, so it
fails (c) and (d) by rule and carries no bar. It is not wasted: it is the input to §5.1's minimum
detectable shift. ⚠ The OI-69 within-versus-cross comparison has **no cross arm** — since OI-434
there is one extract engine.

### 5.4 `latency_by_concurrency` (OI-155) — **REPORT-ONLY**

The missing latency-by-concurrency reading at the admitted 16-wide regime, from the arm's own
gateway ledger joined to the 1 s sampler. It has no threshold and no reader flag could add one
(`scripts/w8-4-step4/readers/oi155_latency.py:1`). Its four join limits are published with every
reading: the bucket is the occupancy the request began QUEUEING in (the ledger's `latency_ms` is
measured from before `_acquire_slot`, so it contains the queueing wait); latency against concurrency
therefore partly measures the queue; sampler and ledger are separate 1 s clocks; non-final retry
attempts are excluded by default. **A diagnostic is not a gate** (D-IMPL-278 decision 1).

### 5.5 `inflight_p50` — the "16 in flight whenever possible" reading: **REPORT-ONLY in this window**

Rev 1 pinned this as a refusal on four axes. **It is DEMOTED to report-only** (round-1 MAJOR-2), and
the reader enforces the demotion rather than leaving it to discipline: `criterion_status` reads
`report-only` and `refused` is `null` unless BOTH a known-worse leg is supplied AND
`--window-metric requests` names a request-denominated window. Neither is available in this window.

**Why — two mechanical reasons, not a judgement call.**

1. **The named known-worse cannot read ≈ 1.** The plan's (d) was "the extract pool narrowed to ONE
   worker; the p50 must read ≈ 1". But extract fans ONE document's batches out unconditionally at
   `EXTRACT_FANOUT_K = 16`, `src/km/claims/extract.py:93`.
   The constant is read in `pass_runner` (the nested per-pass callable inside `prepare_extract`)
   and spent at the fan-out site in `extract_chunks` — `run_fanout(batches, _run_one, k=k, ...)` —
   with no pool term anywhere in it. A one-worker leg therefore reads up to 16, and what it does
   read is the running document's batch count — a document-size property, not the pool width. The
   leg separates, or fails to, for a reason unrelated to the driver.
2. **The window bounds available JOBS, not available REQUESTS.** A running job offers
   `ceil(chunks / batch_chunks_max)` requests, and `c1-b8` HALVES that by construction. A healthy
   candidate can read a lower p50 for the lever's own reason, so a refusal would fire **against the
   thing under test**.

**What a re-pinning would need**, stated so the demotion is reversible rather than permanent:
(i) a known-worse narrowed BY MECHANISM independently of document size — the dispatcher cap for
`gpu-host-gpu-ab` at 1. That is an OPERATOR act (`km.toml` `[hosts.ceilings]` plus a `km-dispatch`
restart; the dispatcher is shared and not per-arm-configurable) and it is forbidden while the
shipped `km.toml` is frozen for the window, so it is not bought here. (ii) an `extract-open` file
counting available REQUESTS rather than jobs — the arm database has both inputs.

**What is still published, and on what axes** (unchanged; these define WHAT is reported):

* **source** — `window-metrics.jsonl`, the 1 s `/metrics` sampler the arm already runs
  (`scripts/session-50/poc_sampler.py:9` documents the row shape). **Not** `/status`.
* **statistic** — the p50 as the LOWER median (an order statistic: a value some sample took).
* **window** — samples whose nearest preceding `extract-open` sample is within the staleness bound
  and reports at least 2 open extract jobs (`queued` plus `running`). Lane P's contract file is a
  30 s poll and its 5 s companion is best-effort; the reader PREFERS the 5 s file when one is
  present (bound 7 s) and otherwise uses 35 s, publishing which file and which bound it used — a
  35 s bound over a 30 s poll would otherwise carry up to 30 s of drain-tail samples into the
  window at every transition (round-1 MINOR-4).
* the histogram of `running`, the three exclusion counts, and the fraction at or above the cap.

⚠ **The dry-run reading is not evidence about this criterion.** On the session-99 run root
(`eval/reports/session-99/w8-4/step2b/claim-arms/hybrid1/`) the reader reads `p50_running = 8.0`
over 13,293 in-window samples. That is a **cap-8 serve being saturated** — the reading is the serve's
own cap, and "refused against a floor of 16" would be the floor being wrong for that serve, not a
known-worse being separated. What the dry-run demonstrates is that the reader's refusal PATH
executes, on a synthetic worse leg; it demonstrates nothing about the criterion.

### 5.7 Verdict rule — deliberately LAST

Read in this order, and stop at the first that fires:

1. **VOID** — any serve-identity move, a tracked-file edit during the drain, a partial leg, or a
   failed §4 serve assertion. Not a pass and not a fail.
2. **REJECT on §5.2** — any Gate C crossing. Zero tolerance; a win on §5.1 does not buy it off.
3. **BROKEN-INSTRUMENT → report-only** — if the §5.1 (d) known-worse `c1-b1` leg does not separate
   from `base-r1` in the slower direction, or if no exact critical value exists at the observed n,
   or if tied magnitudes make the exact null inapplicable.
4. Otherwise the §5.1 reading stands as `EFFECT` (with its direction) or `NO-EFFECT`. **A
   `NO-EFFECT` is published with `|median paired shift|` against the minimum detectable shift**, and
   when the observed shift is below it the reading is "**not detectable under this replicate
   noise**", never "no effect" (round-1 MINOR-2 — the reader writes that sentence itself).

**A verdict is a reading, not an act.** Whatever it says, no key moves in this window: a
`batch_chunks_max` change is a separate owner act taken on the committed numbers.

### 5.7b The gated set as it stands at this writing

**GATED: {§5.1, §5.2}** (this file is PINNED — the DRAFT read "GATED: none"; a verdict is emitted only when the
reader is given the pinned sha). §5.3, §5.4 and
§5.5-when-demoted are report-only always, and no `km.strata_gates` row is written by anything in
this row.

## 7. What is written to the database: **NOTHING**

No reader in `scripts/w8-4-step4/readers/` writes to any database. The arms themselves write only to
their own per-arm database, which is created empty and dropped between arms. `km` is not touched by
this row. No `km.strata_gates` row, no lever, no `config` write.

## 8. Choreography

Leg 0 (the row-3 rehearsal) → `c1-b1` (known-worse) → `base-r1` → `base-r2` → `c1-b8`. Each arm gets
an operator database recreate and the §4 serve assertions. The replicate pair is read, the minimum
detectable shift is computed and THIS FILE IS PINNED, **before** `c1-b8`'s numbers are looked at.

## 9. OPEN before the pin — ALL DISCHARGED at the pin (2026-09-21)

1. DONE — the minimum detectable shift (both signs), the script shas, the `--mds-only` run root and its
   `generated_at_utc` `2026-09-21T07:25:16Z` are in §5.1 ("FILLED AT THE PIN"); the tag's timestamp is later than that root by
   construction (the tag is created after this edit is committed).
2. §5.5 is DEMOTED to report-only and needs nothing before the pin. What a future re-pinning would
   need is stated in §5.5 and is not bought in this window.
3. DONE — lane P delivered the PER-PASS `extraction-passes.json` (`schema` `w8-4-step4/extraction-passes/v2`, 24
   documents in each of `c1-b1`, `base-r1`, `base-r2`), so §5.2 is readable.
4. DONE — the pin: annotated tag `w8-4-pin-c1-prereg`; the file's sha256 is in the tag message and `PINS.md`.

[DRAFT §9 kept for the record: 1. the MDS value, script sha, run root and timestamps — owed by the row-2 executor
after `base-r2` and before `c1-b8` is read; 2. as above; 3. lane P's per-pass `extraction-passes.json` (schema v2),
re-issued at `eval/reports/session-101/lane-q/REQUESTS-for-lane-p.md` §2; 4. the pin itself.]

## 10. What this run does NOT decide

Whether `batch_chunks_max` changes (an owner act). Anything about extraction QUALITY beyond the Gate
C contract — no claim recall, no span novelty and no saturation reading is gated here. The
`min_decode_tps` re-derivation (dropped, D3.5). The C2 `passes_max` question (a separate row, decided
later on committed numbers, D3.4). Anything about the retrieval phase.
