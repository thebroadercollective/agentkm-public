# W8-4 step 4, row 3 — C3(b) RATIONALE WIDTH: PRE-REGISTRATION

**Rev 1 — PINNED 2026-09-21 (session 101, after `c3b-comp-w1`, before `c3b-comp-w4` is read).**

pinned_tag: w8-4-pin-c3b-prereg

**Pinned** by the annotated tag named on the line above; this file's sha256 at the pin is carried in the tag message and in
`eval/packs/w8-4-step4/PINS.md`, and is the `--prereg-sha` the reader is given. From this point every correction is BY
CITATION in the run record. **At the pin the OBSERVED screen populations are 0 of 24 (main) and 0 of 8 (companion) — see §4
"OBSERVED AT THE PIN" and OI-446: the pinned RULE withholds the verdict at n = 0, so the row's verdict-bearing reading is
VOID-BY-POPULATION (a finding, not a null).** [Rev 1 DRAFT header, kept for the record: "2026-09-20, session 101, lane Q.
UNPINNED DRAFT."] Written BEFORE any arm has run.
Same skeleton as `eval/packs/w8-4-step4/PREREG-c1.md`, forked from the standing template
`eval/packs/ocr-bakeoff/PREREG-template.md`. Governing plan row:
`docs/plans/wave-8/w8-4-session-100-step4-plan.md` row 3 (§2.4, §3 C3b-1).

> **UNPINNED gates nothing** (OI-386). The reader emits a verdict token only against a pinned file
> whose sha256 matches: `scripts/w8-4-step4/readers/paired_wall.py:20`.

---

## 1. The question

Does fanning the deferred rationale calls at `[contradiction].rationale_width = 4` reduce the
per-document contradict wall against the shipped serial setting `rationale_width = 1`, `km.toml:1745`?

The fan-out is `run_fanout(pending, _one, k=width, …)` at `src/km/claims/contradict.py:1378`; the
width itself is resolved by `_rationale_width` at `src/km/claims/contradict.py:518`.

## 2. Standing rules

Carried unchanged from `PREREG-c1.md` §2 — LiteLLM names only, cache-busting, dispatcher admission,
production path only, empty denominators `None`, byte parity invalid, partial legs VOID, a
serve-identity move VOIDs the arm, a tracked-file edit during a drain voids the arm, and **no lever
moves on a reading** (D-IMPL-297).

One rule specific to this row: **`[contradiction].rationale_width` is the only key the arms differ
in.** `max_group_pairs` and `max_group_rationales` are in `ADMIN_EDITABLE_EXCLUDE` on purpose and
are not touched — a smaller `max_group_pairs` would WITHHOLD conflicts and would move this reading
for the wrong reason.

## 3. Leg 0 — the OWED live rehearsal, and its ACCEPTANCE

Leg 0 (`leg0-w4`) is this row's FIRST leg and discharges the D-IMPL-285 / OI-417 live rehearsal that
D-IMPL-303 records as still owed: the session-96 marker made no rationale call at all, so width > 1
has never been executed live. Because the per-arm database is created EMPTY, "to the first rationale
call" means a real ingest chain over the two cheapest census documents that did contradict work
(plan probe R11: `4a1021f0febc`, `44af75c9bc88`, ≈ 78 s of E-final chain).

**Acceptance is a PERSISTED CARRIER, never a log line.** The audit row is written at
`src/km/claims/contradict.py:1764`.
Its ref must carry `rationale_width` **4**, `src/km/claims/contradict.py:1792`.
It must also carry `rationale_max_in_flight` **≥ 2**, set from the measured peak at
`src/km/claims/contradict.py:1381`. If that pair of documents mints no rationale call, the
leg escalates down R11's list until one does and records WHICH documents it used. **Leg 0 is never
scored** and contributes to no bar.

## 4. The populations — pinned BEFORE any arm, and the n at which each can be read

The screen is pre-registered as: **documents whose `c3b-w1` (baseline, width 1) per-document
`contradict` duration exceeds 60,000 ms.** It is applied to the BASELINE arm only — screening on the
candidate would select on the thing being measured. `contradict_wall.py` fixes both the stage and the
60,000 ms screen and refuses a run line that tries to change either
(`scripts/w8-4-step4/readers/contradict_wall.py:11`).

Lane Q computed the two populations from the frozen census with a committed probe,
`eval/reports/session-101/lane-q/probes/qa1_c3b_population.py`, output at
`eval/reports/session-101/lane-q/probes/QA1-c3b-population.txt`. Both pinned subset shas reproduce
from the plan's own producer in that same run (`pin match = True` for each).

| subset | sha256 | n over the 60,000 ms floor | exact Wilcoxon critical T | exact sign-test k |
|---|---|---|---|---|
| **main**, n = 24 | `1e6e6d15700fa3da88ed4a1e7448f6857b817365f83e34e1aed67225dd973ce8` | **3** of 24 | **none exists** | **none exists** |
| **companion**, n = 8 | `e7ef73c32606242f0aabe28859d42ff844df9e7e407bb183df7c3061cbf9e6d7` | **8** of 8, by construction | **3** (`P = 0.01953`; 4 gives 0.02734) | **8** (`P = 0.0078`) |

**The finding this table carries, stated before any arm runs.** At n = 3 there is NO exact critical
value at α = 0.025 per tail: the smallest attainable `T_min` is 0 and `P(T ≤ 0) = 1/8 = 0.125`, so
the test cannot reject however the data fall. The exact two-sided sign test cannot reject at n = 3
either (best case `P = 0.25`). **A verdict on the MAIN subset is therefore unreachable by
construction, and this file pre-registers the MAIN-subset contradict reading as REPORT-ONLY.** It is
not a bar that might fail; it is a bar that cannot fire, and CLAUDE.md's construct-validity rule
disposes of that as report-only rather than letting it be read as a null result.

**The companion pair is BOUGHT** (owner ruling D3.3 of session 101: `c3b-comp-w1` / `c3b-comp-w4`
run, and the main pair `c3b-w1` / `c3b-w4` also runs). The companion, n = 8 and 8 of 8 over the
floor, is the only population in which this question has a verdict-bearing reading.

**If the OBSERVED n differs** — the screen is applied to the ARM's own `c3b-w1` durations, and the
census is only the pre-registration device — **the critical value is recomputed at the observed n by
the same exact routine**, `wilcoxon_critical` at `scripts/w8-4-step4/readers/_common.py:128`.
It returns a null critical value when none exists at that n, and the reader then withholds the
verdict. The RULE is pinned; the
number is taken at the n that actually appears.

**OBSERVED AT THE PIN (2026-09-21, from the arms' own width-1 `jobs-per-doc.json`, `documents[].stages.contradict.dur_ms`;
arm records `eval/reports/session-101/w8-4/step4/arms/c3b-w1` (EXIT 0, `wall_clock_s` 4928) and `…/c3b-comp-w1` (EXIT 0,
`wall_clock_s` 3727, `docs_table` `companion.tsv`, `docs_table_sha256` `25bac0a9…`)):**

| subset | documents with a `contradict` stage | max `dur_ms` | median `dur_ms` | **observed n over 60,000 ms** | exact critical at that n |
|---|---|---|---|---|---|
| main, n = 24 | 22 of 24 | 16,578 | 25 | **0** | none exists |
| companion, n = 8 | 8 of 8 | 25,387 | ≈ 1,100 (168 / 2,032 around the middle) | **0** | none exists |

The census's three main-subset documents over the floor read 12,097 / 26 / 8,833 ms in the arm against 877,830 / 435,310 /
172,036 ms in the census. **Why (OI-446):** `contradict` compares a document's pole claims against the STORE; the E-final
census store held 671 documents, an arm database holds only its own subset, so the rationale workload the width lever
parallelises barely exists — the same corpus-context mechanism that broke leg 0's R11 ranking (D-IMPL-308). By the rule
pinned above the reader withholds the verdict at n = 0 on BOTH subsets: §5.1 is VOID-BY-POPULATION and §5.2 stays
report-only. Whether the lever is re-measured on a populated store (a clone of `km`), read from production telemetry after
the restore, or dropped is the owner's decision at the readout (OI-446 a/b/c) — not decided here.

## 5. The bars

### 5.1 `paired_contradict_wall` on the COMPANION subset — **the verdict-bearing bar**

**The reading.** The per-document paired difference `c3b-comp-w4 − c3b-comp-w1` of the `contradict`
stage wall in ms, over the companion documents passing the §4 screen, tested by the exact two-sided
Wilcoxon signed-rank at α = 0.05, rejecting at `T_min ≤ 3` at n = 8. Pairing is by **sha256** (each
arm's database is created empty, so `doc_id` cannot pair). Pre-registered direction:
`candidate-faster`. The SUM is report-only.

**Construct notes.**
* **(a)** the time the rationale loop spends: serial at width 1 versus fanned at width 4.
* **(b)** the eligible pole-pair count (a corpus property, held fixed by using the same documents in
  both arms); `max_group_pairs` / `max_group_rationales` (untouched, §2); contention from any
  co-running extract lane (there is none — arms are strictly serial); the refused-`/acquire` tax that
  D-IMPL-303 NOTE-2 predicts at up to k per dispossessed worker; the non-rationale part of the stage,
  which does not fan out at all and dilutes the effect toward the null.
* **(c)** computed, not assumed: the exact critical `T = 3` at n = 8 and `k = 8` for the sign test,
  from `eval/reports/session-101/lane-q/probes/QA1-c3b-population.txt`. The population's own ceiling
  is also computed there: 89 census documents exceed 60,000 ms and carry 95.2 % of the corpus
  contradict wall (plan probe Q9), and the companion's eight are drawn from exactly that population,
  so the arm is measured where the work is. ⚠ **At n = 8 the test rejects only when the wrong-way documents' RANKS SUM to ≤ 3** — the
  admissible wrong-way rank sets are `{}`, `{1}`, `{2}`, `{3}` and **`{1, 2}`**, i.e. at most one
  wrong-way document of rank ≤ 3, or the two smallest. (Rev 1 said "at most one document moves the
  wrong way", which is false by the same error class this lane struck in the plan's "≥ 19 of 24"
  — round-1 MINOR-1.) A demanding bar either way, stated here so no one reads a non-rejection as
  evidence of no effect.
* **(d)** **known-worse: width 1 IS the known-worse**, and it is measured rather than assumed —
  D-IMPL-303 records the serial loop's in-flight peak of **1** against fan-out's **≥ 2**, and leg 0
  prints both from the persisted `contradict.run` ref (§3). If leg 0's ref does not show
  `rationale_max_in_flight ≥ 2` at width 4, the mechanism is not doing what the bar assumes and this
  bar is REPORT-ONLY.

### 5.2 `paired_contradict_wall` on the MAIN subset — **REPORT-ONLY** (see §4)

Only 3 of the 24 main-subset documents clear the 60,000 ms screen and no exact critical value exists
at n = 3. Published with its n, its three per-document differences and its exclusion counts, and
with NO verdict token. It is not evidence for or against the companion reading.

### 5.3 Report-only companions, published beside every bar above

* the **rationale call count** per arm;
* the **refused `/acquire` count** (D-IMPL-303 NOTE-2 predicts up to k per dispossessed worker);
* the **in-flight peak** per arm, from the persisted `contradict.run` ref, not from a log line;
* the **n at which the critical value was taken** and the exclusion lists both ways.

None of these carries a threshold.

### 5.7 Verdict rule — LAST

1. **VOID** — serve-identity move, tracked-file edit during the drain, partial leg, failed serve
   assertion.
2. **BROKEN-INSTRUMENT → report-only** — leg 0's ref does not show width 4 with
   `rationale_max_in_flight ≥ 2`; or no exact critical value exists at the observed n; or tied
   magnitudes make the exact null inapplicable.
3. Otherwise §5.1 stands as `EFFECT` (with direction) or `NO-EFFECT`, and §5.2 is published
   report-only regardless.

### 5.7b The gated set at this writing

**GATED: {§5.1}** — this file is PINNED (the DRAFT read "GATED: none"); at the observed companion n of 0 the pinned rule
withholds the verdict, so §5.1 is VOID-BY-POPULATION in this run (§4). §5.2 and §5.3
are report-only always. No `km.strata_gates` row is written by anything in this row, and the
instrument attaches no trust-ladder machinery (D-IMPL-278 decision 1).

## 7. What is written to the database

The ARMS write their own per-arm database only (including the `contradict.run` audit rows §3 reads).
**No reader writes anything**, and `km` is not touched by this row. Tension rows are never deleted by
anything here; nothing sets `claims.superseded_by`.

## 8. Choreography

`leg0-w4` (rehearsal, never scored) → `c3b-w1` → `c3b-w4` → `c3b-comp-w1` → `c3b-comp-w4`. Each arm
takes an operator database recreate and the serve assertions of `PREREG-c1.md` §4. Arms are strictly
serial: one engine, one worker set, one fixed arm database name.

## 9. OPEN before the pin — ALL DISCHARGED at the pin (2026-09-21)

1. DONE — lane P's `jobs-per-doc.json` carries a `contradict` stage per document that reached it (`kind`
   `w8-4-step4-jobs-per-doc`; 22 of 24 main, 8 of 8 companion).
2. DONE — leg 0's persisted `contradict.run` refs: `eval/reports/session-101/w8-4/step4/arms/leg0-w4/leg0-acceptance.json`
   (`accepted` true, `rows_detail` audit ids 1304 / 3061 / 3689, `rationale_width` 4, `in_flight` [1, 1, 2]) with the
   documents in `…/leg0-w4/docs.used.tsv` (the three documents sharing the most tensions on live `km`, D-IMPL-308 — the
   R11 pair minted no rationale call).
3. DONE — the observed n over the screen is **0 of 24** and **0 of 8** (§4 "OBSERVED AT THE PIN"); no exact critical value
   exists at n = 0, so the reader withholds the verdict (VOID-BY-POPULATION, OI-446).
4. DONE — the pin: annotated tag `w8-4-pin-c3b-prereg`; the file's sha256 is in the tag message and `PINS.md`.

[DRAFT §9 kept for the record: 1. lane P's `jobs-per-doc.json` with a `contradict` stage (REQUESTS-for-lane-p.md); 2. leg 0's
`contradict.run` ref and documents; 3. the observed n after `c3b-w1` / `c3b-comp-w1` and the critical value recomputed there;
4. the pin itself.]

## 10. What this run does NOT decide

Whether `rationale_width` changes (an owner act on the committed numbers). Anything about the QUALITY
of the rationales — this row measures wall time only, and a faster rationale is not a better one.
Anything about tension precision or recall. Whether the C3(b) question should instead be re-asked at
W8-6 on the full E-final tension population.
