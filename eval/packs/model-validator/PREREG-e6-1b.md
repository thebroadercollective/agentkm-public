# E6 round 1b — PRE-REGISTRATION (window `w1b-ingestion`)

## Rev 4 — **RUNNABLE**, 2026-09-06, session 72

> ## ✅ THIS REVISION IS A RUNNABLE PRE-REGISTRATION
>
> **Rev 4 — 2026-09-06 04:35Z (commit `2a2e34bb`), session 72. Every BEFORE-RUN item is CLOSED in writing: [OPEN-1]
> [OPEN-2] [OPEN-3] [OPEN-4] [OPEN-6] [OPEN-7] [OPEN-9] [OPEN-10] [OPEN-13]; before-pin items closed:
> [OPEN-5] [OPEN-8]; [OPEN-11] settled as semantics (A); [OPEN-14] is a record. The stability soak
> that [OPEN-10] closes on is RECORDED AS PASS (§9, all thirteen refusals). `[meta].ocr_pack_sha256`
> and the gate pack's per-language n are written (§5). The mechanism lane of [OPEN-3] is MERGED on
> main (§7.1). The bars file carries the same numbers (`bars-w1b-ingestion.toml`: the X rule,
> `ocr_pack_sha256`, `throughput_per_stream` 0.5 / 0.0).**
>
> **Rev 1, Rev 2 and Rev 3 were DRAFTS; Rev 4 is the pre-registration the incumbent's soak and legs
> run against.** This commit must be an ancestor of `[meta].pinned_commit` (§13 step 8).
>
> * **Still owed BEFORE the pin only** — [OPEN-12] (metric B's interval family and margin width).
> * **Owed before the incumbent's OCR LEG (not before the soak):** the Fable-silver transcription of
>   the staged gate pack (two blind passes over `eval/silver/ocr-1b-lightmedium/staged/`), alignment
>   and adjudication — the E5 leg-3 procedure on the pack whose identity is pinned here.
>
> Nothing in this file may be edited after the Rev 4.1 commit (the records-only fold of the Rev-4 review) except the DERIVED numeric outputs
> written between the incumbent's LAST leg and `pinned_utc` (plan §2.5 `[W2]`), each recorded with
> its probe record.

**Revision log.** **Rev 4.1** (2026-09-06 ~05:00Z, session 72) — records-only fold of the Rev-4 Fable review (`prereg-rev4-round1.md`: F1 §14 stale marker, m-1..m-5); no number changed; the no-edit rule below is anchored on THIS commit. **Rev 4** (2026-09-06 04:35Z (commit `2a2e34bb`), session 72) — RUNNABLE: [OPEN-6] CLOSED (pack sha
`f9c1b603…`, RU 35 / EN 85, S72 ruling 9, option A — fresh 35, alternatives B/C not taken); [OPEN-10]'s
stability soak RECORDED AS PASS (all thirteen refusals; §9 carries the cells and the machine-read identity
block); the [OPEN-3] mechanism commit recorded (`29ec11bb`, lane `64527e93..185e5656`, Fable rounds 1–4,
incl. `require_pinned`'s w1b rule-required refusal); `bars-w1b-ingestion.toml` gains `ocr_pack_sha256` and
`throughput_per_stream` bound 0.5 (S72 ruling 5 as amended) in the same commit, and the two test
expectations that pinned the old placeholders move with it. No number in this revision was read off a 1b
run. **Rev 3** (2026-09-06, session 72) — applies the EIGHT owner rulings of the
session-72 sitting (all ruled 2026-09-06 ~02:50Z), each recorded at its own section AND in §15:
[OPEN-1]/[OPEN-2]/[OPEN-3] — X is pinned as the RULE with **s = 0.40**, and the three owed mechanism
pieces are BUILT rather than a fixed level pinned; [OPEN-4] — **N = 6** stands, with N = 3 recorded
as the equally pinnable alternative; [OPEN-5] — **parity 1.0 ratified as the ratio ceiling** (a
policy constant) and `throughput_per_stream` pinned at **bound 0.5, tolerance 0.0**, GATED (owner
amendment 2026-09-06 ~03:00Z (commit `018a4d75`) — "stick with the plan"; §12 rule 5 is unchanged);
[OPEN-7] — OI-288 **option A**; [OPEN-8] — the RU severe reported cell is **LABELLED AND WITHHELD**;
[OPEN-9] — **all thirteen soak refusals ratified as written**, no narrowing; [OPEN-10] — CLOSED ON
EVIDENCE, with the serve described, PINNED, and its stability soak path recorded (**verdict PENDING,
written in Rev 4 — only a recorded PASS lets step 2 run**); [OPEN-13] — the
**empty overlay is pinned, no discovery pass**. **[OPEN-6] stays OPEN**: the OCR gate pack is not
built, so its sha list and per-language n remain placeholders and the file is NOT RUNNABLE. No
number in this revision was read off a 1b run. **Rev 2** (2026-09-05, session 71) — folds the Fable adversarial review
`eval/reports/session-71/e6/reviews/prereg-e6-1b-rev1.md` (verdict FOLD; 0 blockers, 5 majors,
8 minors), every mechanism claim RE-VERIFIED against the working tree carrying the round-4/5 folds
of lanes E1/E2/E3/E5 (`ceiling_probe.py`, `soak.py`, `arms.py` modified and NOT yet committed —
see §9's harness-commit note). F1: §1.2's "the check is real here" and `N = max(pinned N, F)` are
DELETED — the family probe emits a constant `0.0` flagged `refusal_is_inert: true` and no committed
mechanism can contradict a pinned `N ≥ 0`. F2: §7.2's fractional 3-vs-6 tally is REPLACED by the
scorer-lattice tally the committed script now emits (re-run at the fold: N = 3 → 9 tolerate /
1 straddle / 5 fail; N = 6 → 10 / 5 / 0), the fractional one demoted to a labelled footnote.
F3: §12 rule 5 corrected — `realcorpus_floor` is the ONLY row that can read `condition`. F4: §7.1's
retired `--run-root` runline is REPLACED by the real two-step (`ceiling_probe --bar` → `xn_derivation
--probe-json`). F5: the NOT-RUNNABLE banner above, the before-run/before-pin split in §15, and
step 0 of §13. Minors F6–F13 folded: §9's enforcement paragraph and refusal 2 (`Infinity`), symbol
citations in place of stale line numbers, the three `arm-register` doors and the realcorpus header
refusal added, §15's OPEN allocation corrected ([OPEN-4]/[OPEN-12] are the CONTROLLER's
pre-registrations under decision 3, subject to owner veto), `deliberately_inert` pre-registered,
§6's resume-plan sentence corrected, the X = 0 edge case and the bars-file `[scope]` comment
correction added, and metric B's / the throughput ratio's (c) marked PENDING. No number in this
revision was read off a 1b run. Rev 1 (2026-09-05, session 71) — first draft, written BEFORE any 1b arm has been
served and before the OCR gate pack exists. Governing plan:
`docs/plans/evolution-2/e6-round-1b-plan.md` **Rev 8.1**, whose §5 decisions 1–11 were RULED at the
owner sitting 2026-09-05 (**D-IMPL-247**). Form borrowed from `eval/packs/model-validator/PREREG-e6.md`
(window 1); its numbers are not.

**Not one number in this document was read off a 1b run.** Every figure that appears is either (i) a
FROZEN window-1 reading, quoted as the exploratory prior being replicated and never compared with a 1b
number, or (ii) a pre-registered constant. The DERIVED numeric bounds (`ceiling_probe` values, metric
A's level, metric B's bound) are written between the incumbent's LAST leg and `pinned_utc`, per plan
§2.5 `[W2]`, and nothing is written after the candidate starts.

**The numeric bars are NOT in this file.** They live in `eval/packs/model-validator/bars-w1b-ingestion.toml`,
which is what the code reads; this document states the same rules in prose so a human can agree to
them. **Where the two disagree, the bars file governs and the prose is the defect.** The file ships
`[meta].pinned = false` with inert placeholders.

**Nothing here amends the window-1 pin** (`e6-pin-w1-ingestion`, commit `02799e62`). Window 1's
NO-SWAP stands as the pre-registered outcome of its bars; its two defective bars are RECORDED as wrong
(OI-287, OI-288) and are not edited. Round 1b is a NEW pre-registration with its own bars file
(`bars-w1b-ingestion.toml`), its own comparator
(`oi144-scope/aliases-overlay-w1b-ingestion.json`, shipped `{}`,
sha256 `ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356` at HEAD) and its own tag
(`e6-pin-w1b-ingestion`).

**Every section below carries a "how it is enforced by code" line naming the function.** Where a value
or a form is not yet ruled, the section carries an **OPEN** marker and the item is repeated in §15,
which says WHEN it must close (before the incumbent's soak, or before the pin) and WHO owes it — an
**owner ruling** or a **proposed controller pre-registration subject to the owner's veto**.

---

## 0. Standing rules that bind every arm

These are window 1's §0 rules, carried unchanged except where a `[B1]` per-window scoping is named.
The window-1 file's §0 table (LiteLLM names only, probe-by-family, cache-bust OI-57, dispatcher
admission, production extraction path, byte-parity-is-invalid OI-69, trust labels), its
pre-registered extraction call (k = 3 replicates, batches of 4 chunks, BASE schema, window 65535,
`temperature = 0.0`, read timeout 1900 s, symmetric 30720 cap, `known_attributes=[]`,
`reference_plane=False`), its dispute-by-exclusion rule (D-IMPL-226), its checkpointing rule, its
serving contract and its nine VOIDING conditions all bind round 1b verbatim and are not restated here.

The rules that are 1b-specific, or that 1b tightens:

1. **The freeze is PER WINDOW `[B1]`.** This pin freezes exactly two paths:
   `eval/packs/model-validator/bars-w1b-ingestion.toml` and
   `eval/packs/model-validator/oi144-scope/aliases-overlay-w1b-ingestion.json`. It does NOT freeze
   `bars.toml` or `aliases-overlay.json` — those are window 1's frozen pair and editing them would
   break every future w1 render.
   *Enforced by:* `bars.bars_rel(window)` / `bars.overlay_rel(window)`,
   `bars.check_git_freeze(bars, window=…)` over `[bars_rel(w), overlay_rel(w)]`,
   `bars.pin_tag_for(window)`, `common.WINDOWS`. **Functions, not line numbers** — Rev 1 carried
   four stale line cites copied out of the plan; every citation in this file names a symbol a
   reader can `goToDefinition`.
2. **Every incumbent artefact is scored BEFORE `[meta].pinned_utc`**, TZ-aware, file by file. The ONE
   exemption is the incumbent's `scope/scored.json` re-scored after the pin under the pinned overlay,
   accepted only against `[meta].baseline_scope_raw_sha256`.
   *Enforced by:* `scorecard`'s per-file stamp check; a naive (TZ-less) stamp is exit 4.
3. **No `--resume`, no re-run, no re-registration of the incumbent after the pin.**
   *Enforced by:* `[meta].baseline_scope_raw_sha256` + `scope --rescore`'s `raw_sha256` equality.
4. **The SOAK is a precondition, not a promise** (decision 4). Each serve holds 16-wide extract +
   8-wide OCR for 120 minutes with zero `DISPATCH_ENGINE_DOWN` before its arm registers. §9.
   *Enforced by:* `soak.soak_refusal` / `arms.register_arm` exit 7; `scorecard._soak_block` withholds
   tier 0 for an arm with no `soak.json` (schema-2 windows only).
5. **BOTH arms re-run tier 3.** The OI-286 latch's `dispatch_alerts_coverage` flag is verdict-bearing
   (`census.diff`'s coverage flag, under `[verdict].tier3_flag_blocks_swap`), so a latched candidate
   cannot be compared with an unlatched w1 incumbent tier 3. The failed-jobs census is
   `census`'s `km.jobs` `status IN ('failed','blocked')` roll-up, read as `totals.failed_jobs.total`.
6. **X and N are pre-registered HERE, before the incumbent's 1b run** (decision 3). §7.
7. **The three NEW reader refusals are schema-2 scoped `[Y4]`** — the throughput rows' `/version`
   build-equality withhold, the tier-0 withhold for a missing `soak.json`, and the OCR rows'
   `ocr_pack_sha256` withhold. A `w1-ingestion` re-render is unchanged.
   *Enforced by:* `bars.reader_rules_apply(window, bars)`,
   `bars.LEGACY_READER_WINDOWS = ("w1-ingestion",)`.
8. **Never `--write-gates`.** A validator arm must not move `km.strata_gates`.
9. **Empty denominators are `None`, never `0.0`**, in every tier.

**OPEN — owner ruling owed [OPEN-13]:** window 1's overlay was populated by a pre-pin discovery pass
(D-IMPL-243 #6) because `emission_recall` was GATED. In 1b `emission_recall` is report-only
("vocabulary agreement; ceiling ≈ 0.1", never gated), so the default proposed here is **no discovery
pass; `aliases-overlay-w1b-ingestion.json` is pinned as the empty `{}` it ships as**, and the
unmappable-key disposition is recorded as not-in-force for any gated bar. The owner ratifies that, or
commissions a discovery pass before pin step 3.

**CLOSED (S72 ruling 7, 2026-09-06) — option A, as proposed.**
`oi144-scope/aliases-overlay-w1b-ingestion.json` is PINNED as the empty `{}` it ships as
(sha256 `ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356`); **no discovery pass is
commissioned**, and the unmappable-key disposition is recorded **NOT IN FORCE for any gated bar** in
this window. Nothing before the run waits on it.

---

## 1. The gated bars — FORMS, construct validity, and the probe that fills each value

Ten bars gate in this window. For each: the FORM as the bars file encodes it; the plan §2.7
construct-validity answers (a) what model property moves it, (b) what else moves it, (c) its
ceiling/floor under the arms' REAL emissions, (d) does it separate; and the `ceiling_probe` that fills
its value between the incumbent's last leg and `pinned_utc`.

**How every probe is invoked, and enforced.** The scorecard runs each as
`python eval/tools/model_validator/ceiling_probe.py --run-root R --window w1b-ingestion --arm incumbent --bar <label>`
— one JSON object on stdout with a numeric `value`. A shared subcommand serves several bars, so the
script DISPATCHES on `--bar`; a label it does not serve exits non-zero and the scorecard records that
as a WITHHELD reason, never a pass. `bars.require_pinned` REFUSES a threshold beyond its recorded
`ceiling_probe.value` (`bars._probe_refusals`: `bound > value` for a stricter-is-higher bar,
`bound < value` otherwise) and `scorecard._verify_ceiling_probes` RE-RUNS the script and re-compares.
`ceiling_probe --all` writes the whole table to `ceiling-probes.json`, from which the pin step copies
all four pinned keys `{script, value, arm, utc}` verbatim.
*Enforced by:* `ceiling_probe.probe` / `ceiling_probe.PROBES` / `preflight_run` / `preflight_bars`;
`bars.require_pinned`; `scorecard._run_ceiling_probe` / `_verify_ceiling_probes`.

### 1.1 `[scope].metric_a_bound` — metric A, per-100 half (rule 3 v2 conjunction)

**Form.** `incumbent − candidate ≥ X` on `metric_a.unscoped_collisions_per100` — unscoped distinct-fact
collisions per 100 **scope-item claims** (§3). Stricter-is-higher. Metric A's rule-3 term is itself a
CONJUNCTION with §1.2, and the rating's `terms` payload names WHICH half failed
(`metric_a_per100` vs `metric_a_family_layerskip`), never a bare "metric A not met".

**(a)** Emitting the discriminating scope key on a multi-condition fact — the OI-144 defect.
**(b)** The pinned numeric-token subset value rule (LARGE: it is worth the candidate's whole w1 reading,
23 → 0, and moves the ceiling 98 → 69 groups — pinned in code, §3); claim volume (8.6 %: 1,938 vs 1,771
scope-item claims — absorbed to first order by the per-100 form and by the conjunction with
`realcorpus_floor`); pack composition (LARGE: ONE family carries 99 of the incumbent's 103 — which is
why the bar is a conjunction with §1.2); surface variance (0 % under the pinned rule:
`group_fragmentation_rate` = 1.000 on both arms); replicate spread (±4.5 %); serving build / batch
rotation (**size UNKNOWN, not separable on w1** — which is why X is proposed as a RULE against the
incumbent's own 1b reading, §7); the entity-discriminator habit (a confound in the OTHER direction —
`discriminator_in_entity_rate` 0.7178 inc vs 0.9083 cand — REPORTED beside, and the reason metric A is
never read alone).
**(c)** *1b, computed at the pin (S73, `ceiling_probe metric-a`): the incumbent's own rate 5.727319 per 100 (113 abs, n 1,973; distinct-fact groups 6.639635 per 100 / 131 abs) ⇒ X = 2.290928 (§14).* NOT 1.0. The ceiling is every distinct-fact group: w1 replay 5.8824 (inc) / 3.8961 (cand) per
100; floor 0 by scoping everything AND by the entity-discriminator habit. The denominator choice moves
it ≈ 15 %, which is why §3 names one.
**(d)** Yes — 99 → 0 on the layerskip family under every group key tried.
**Probe.** `ceiling_probe metric-a`, reading `<inc>/scope/raw.jsonl` + `scored.json`. Its value is the
incumbent's own `metric_a.unscoped_collisions_per100` (no candidate can reduce a rate by more than the
incumbent carries); the 5.88-class group ceiling and the denominator are printed beside it.
⚠ **`require_pinned` is an IDENTITY on this bar under the RULE form** — see §7 and **[OPEN-3]**.
**[OPEN-3] is CLOSED (S72 ruling 2, 2026-09-06): the three mechanism pieces are BUILT**, so the
identity is no longer the only check — the bars file carries `[scope].metric_a_bound_rule`, the probe
emits `derived_bound`, and `scorecard._verify_ceiling_probes` refuses `metric_a_bound != s × value`
(§7.1).

### 1.2 `[scope].metric_a_family_bound` — metric A, family half

**Form.** `candidate ≤ N` absolute on `metric_a.family.layerskip.unscoped_collisions_abs`.
`metric_a_family = "layerskip"`, k = 5 pack items (`sc-020`…`sc-024`, all `en`), 3 replicates =
15 item-replicate slots. Stricter-is-lower. **k = 5 is stated beside N because the test has 1/5
resolution**; `[scope].directional_family_n = 10` is a DIFFERENT quantity and is not it.
**(a)** as §1.1, on the family where the w1 defect is densest and unambiguous.
**(b)** Batch rotation (**size UNKNOWN — not measurable from w1; direction can only RAISE the
candidate's count from 0**; N is an ABSOLUTE bound, so no ratio absorbs it); claim volume (family
465 inc vs 216 cand scope-item claims, 2.2×; and the candidate's own per-slot volume moves 5 → 34
within the run); dropped replicate slots (`n.replicate_slots_dropped` must be read beside N); the
value rule (≈ 0 here — layerskip values are bare distinct numerics and read 99 under both rules).
**(c)** Floor 0 (achieved by the w1 candidate on all 15 slots); the incumbent's real emission is the
item-deterministic vector `0/0/0, 8/8/8, 8/8/8, 11/11/11, 6/6/6` = 99.
**(d)** Yes — the cleanest separation in the round (99 vs 0); it is a REPLICATION test of a known
reading, which is why the run is fresh (decision 2).
**Probe.** `ceiling_probe metric-a`, same read. Its value is `0.0` — the ACHIEVABLE FLOOR of the
family, NOT the incumbent's 99 (emitting 99 would refuse every N below 99 and leave the bar
unpinnable). **`ceiling_probe._metric_a` returns that `0.0` UNCONDITIONALLY and flags the record
`refusal_is_inert: true`.** Nothing measures an achievable floor `F`; there is no branch in which
`F > 0`. Rev 1's "if the 1b pack yields a non-zero achievable floor F, N is re-derived as
`max(pinned N, F)`", and its "the check is real here, unlike X's", are **WITHDRAWN — they described
a probe that was never built** (lane E5 rounds 4–6, `family_probe_refusal_is_inert = true`,
`require_pinned_can_contradict_a_pinned_n = false`). "Any negative N is refused" is vacuously true
and is not a defence either.

⚠ **What this means for N's refusal: there is none.** `require_pinned`'s rule on a stricter-LOW bar
is `bound < value`, and no `N ≥ 0` is below `0.0`, **so no committed mechanism can contradict any
pinned N.** N is a BARE pre-registered number, exactly as X's level is under the rule form — the two
are equally undefended by code, and Rev 1 stated the opposite. The only committed mechanisms that
touch a pinned N (verified in the working tree at the fold) are: `bars`'s M4 refusal of the SHIPPED
inert `1e6` (a bar nobody chose, `bars.SHIPPED_INERT`); the scorecard's rating term
`cand_fam <= N + EPS`, with an ABSENT family cell rendered `unmeasured` AND withheld (the fail-safe
direction, invariant 5); and `scorecard._verify_ceiling_probes`, which re-runs the probe and
re-reads the constant `0`. **N's defence is the written pre-registration plus that rating term, and
nothing else.**

**OWED HARNESS WORK, not a thing that exists** — recorded here beside X's three pieces (§7.1) so the
two gaps are visible together: the family probe could emit the CANDIDATE slots' structural maximum
(`Σ ⌊claims / 2⌋`, the most disagreeing groups the scorer can count — §7.2's lattice) instead of a
bare `0`, which would make an N above the reachable maximum refusable. That is a probe change, it is
NOT on main, and this PREREG does not assume it.

### 1.3 `[scope].metric_b_bound` — metric B, presence stability

**Form.** `candidate ≥ bound` on `metric_b.presence_stability` = labels/facts anchored in ALL k
replicates ÷ anchored in ≥ 1. Stricter-is-higher. The bound is DERIVED (§8.1).
**(a)** Claim-set stability across replicate passes.
**(b)** Batch rotation (BY DESIGN — `--rotate` makes this production's condition, so the w1 fixed-batch
figure is NOT on this scale and is never compared with a 1b number); the R1–R4 anchoring rule;
non-batch-invariant decode (OI-69); dropped replicate slots (a stated CONDITION of the margin rule);
silence (emitting only easy facts reaches 1.0 — which is why metric B is gated only inside the
conjunction with `realcorpus_floor`).
**(c) FILLED at the pin (S73, 2026-09-06 11:54:33Z) — `ceiling_probe metric-b` reads the incumbent's 1b `scope/scored.json`: point estimate 107 / 129 = 0.829457 (`n = metric_b.n.labels_anchored_ge1_replicate` = 129, `replicate_slots_dropped` = 0, so §8.1 applies unadjusted); the pinned floor is the one-sided 95 % Wilson lower bound **0.76836** (margin 0.061097; `eval/reports/session-73/e6/pin/metric_b_wilson.py`), i.e. a candidate passes at ≥ 100 of 129 labels anchored in all three replicates. The ceiling under the arms' REAL 1b emissions is therefore 0.829457 (the incumbent's own reading under `--rotate`), not the nominal 1.0.** *(Rev 4.1 read:)* PENDING — computed by `ceiling_probe metric-b` at the pin. The nominal ceiling is 1.0,
reachable by silence, and the floor 0; but **the ceiling under the arms' REAL 1b emissions cannot be
computed before the run**, and the (d) evidence below is on the w1 FIXED-BATCH scale this file
itself says is not comparable with a `--rotate` reading. The cell is filled from the incumbent's own
1b `scope/scored.json` at §13 step 8 and is a placeholder until then.
**(d)** Thinly. On the w1 numbers the rule's bound × the candidate's n gives 107.48, so 108 passes and
107 fails — the w1 candidate's 107 sits exactly on the boundary integer, and an arm of EQUAL quality
fails with probability `P(Bin(121, 0.934959) ≤ 107) = 0.026`. **Stated as a caution: on the 1b scale
this bar may be near a coin flip; the round's discrimination is expected from X, N and
`realcorpus_floor`.**
**Probe.** `ceiling_probe metric-b`, reading `<inc>/scope/scored.json` presence counts. Its value is
the incumbent's own point estimate, with `n = metric_b.n.labels_anchored_ge1_replicate` printed — a
floor above what the incumbent reaches is a bar the baseline itself fails, and is refused.

### 1.4 `[tier2].realcorpus_floor` — the conjunction's ONLY silence penaliser

**Form.** `abs-delta`, `bound = −0.05`, `tolerance = 0.05`, `metric = deterministic_floor_recall`,
`file = tier2/realcorpus.json`, `higher_is_better = true`. **CARRIED from w1 unchanged**: nothing this
round changes the silver, the matcher or the chunk set (the same 1,368 `silver-final.jsonl` facts over
the same 197 chunks), so a re-pin would be a threshold change with no new evidence behind it.
It is BOTH verdict rule 4 and rule 3 v2's third term, read the same way in both places (`ok` OR
`condition`) — a −0.10 recall delta must not mean two things in one file.
**(a)** Silver-fact recall on real chunks — the silence penalty.
**(b)** The deterministic verbatim matcher; silver coverage; terse-vs-verbose emission.
**(c)** *1b, computed at the pin (S73, `ceiling_probe realcorpus`): incumbent recall 0.305556 (418 of 1,368 facts, 197 chunks) ⇒ probe value 0.694444, chunk-bootstrap SD 0.027634 (seed 20260905, B 2000; §14).* Recall's ceiling is 1.0; w1 read 0.302 (inc) vs 0.274 (cand), 413 vs 375 matched of 1,368.
**(d)** Yes for silence; its SE is reported by a bootstrap over chunks.
**Probe.** `ceiling_probe realcorpus`, reading `<inc>/tier2/realcorpus-matched.jsonl` — the PER-FACT
match vector the 1b leg persists (`realcorpus_leg.MATCHED_FILE`); `realcorpus.json` carries totals
only. Value shipped = `1.0 − incumbent_recall` (the most extreme benefit-signed delta the arms can
reach). The chunk bootstrap (B = `BOOTSTRAP_B` = 2000, seed `DEFAULT_SEED` = 20260905, resampling unit
= the CHUNK, q2.5 / q97.5 and the SD) is RETAINED as **report-only** `unpaired_level_noise_*` keys:
it is one arm's LEVEL noise, while the gated quantity is `cand − inc` over the SAME chunks, whose
paired bootstrap is typically NARROWER.
⚠ **A pin MUST use the default seed** — `ceiling_probe` marks a non-default seed `pin_eligible: false`.
⚠ **The probe REFUSES a match vector that is not a leg's own.** `ceiling_probe._matched_header` reads
row 0 rather than dropping it and refuses a vector with **no `_header` row**, a header whose `kind`
is not `realcorpus_leg.MATCHED_HEADER`'s, or a header carrying **ANY extra truthy key** — which is
how a fixture or dry-run writer marks a vector as `SYNTHETIC` (with its `synthetic_reason` printed in
the refusal). A band computed on a synthetic hit allocation therefore cannot reach the sitting as a
value or as an `unpaired_level_noise_*` row. It also refuses a fact row with no `chunk_id` (rows
would fuse under the string `"None"` and silently change the bootstrap unit).
**[OPEN-11] — SETTLED as semantics (A); (B) is a RECORDED REJECTED ALTERNATIVE, not a ruling owed.**
Plan §2.5/§2.7 already make the probe value the reachable extreme and the chunk bootstrap the SE
"reported", so (A) — the reachability reading above — IS the plan's reading and is what ships.
Semantics **(B)**, the unpaired noise band as the gated value with its meaning corrected to say so,
is a one-line change of `value` and is recorded as the alternative NOT taken. No real per-chunk match
vector exists yet (w1 has none), so **no candidate number for (B) may be quoted before the
incumbent's own 1b realcorpus leg has run.**

### 1.5 `[tier2].ocr_clean_median_cer` — RU GATED, EN REPORT-ONLY (decision 5, option A)

**Form.** `abs-delta`, `bound = −0.005`, `tolerance = 0`, `kind = abs-delta`,
`metric = clean_nonfigure_median_cer`, `file = tier2/ocr.json`, `higher_is_better = false`,
**`languages = ["ru"]`**. `abs-delta` is the BENEFIT-SIGNED delta ≥ bound, so "candidate median ≤
incumbent median + 0.005" IS `bound = −0.005, tolerance = 0`: slightly worse is `ok` and swap-eligible.
The alternative encoding (`bound = 0, tolerance = 0.005`) makes each slightly-worse language a
CONDITION, and two conditions exceed `swap_with_conditions_max_breached_tier2 = 1` ⇒ NO-SWAP — the same
bar text, the opposite verdict. A RATIO is withdrawn: a median that reads 0.0000 on 17–20 of 30 EN
pages is not a ratio's denominator.
**The tier is the NON-FIGURE clean tier** — `quality_tier == "clean" AND NOT layout_class.startswith("figure")`
(`ocr_arm._is_clean_nonfigure`). w1's `clean_tier_median_cer` (figure-contaminated) is still emitted,
report-only.
**(a)** Clean-page CER.
**(b)** The tier definition (figure pages at CER 1.6–20.9 sat INSIDE w1's "clean"); the median
convention at even n (moves RU by ≈ 0.0011, a fifth of the tolerance — §4); the LANGUAGE SET (without
`Bound.languages` this bound gates EN too, and an EN breach at tolerance 0 is NO-SWAP); and above all
**PACK COMPOSITION, the largest mover — pinned by `[meta].ocr_pack_sha256`, not assumed** (§5).
**(c)** *1b, computed at the pin (S73, `ceiling_probe ocr-clean`): the incumbent's RU clean-non-figure median CER on the gate pack is 0.007053 (n 35; EN report-only 0.002304, n 84 — one of the 85 EN pages has no silver, §14).* CER's floor is 0.0, so the largest benefit-signed delta reachable is the incumbent's own median.
**(d)** RU weakly; **EN no** — floor-saturated at 0.0000 on both arms (17/30 and 20/30 pages at exactly
zero), which is why EN is REPORT-ONLY at the median with its p75/p90 as `report` rows.
**Beside the gated RU row (Rev 4, S72 ruling 9, pack `eval/silver/ocr-1b-lightmedium/`):** RU n = 35 over 5 documents
— a census of every unspent reachable RU synthetic light/medium page, not a draw; GOST-70177-22 supplies 14 (40 %) and
energy_ru_coal 10 (29 %), so the gated median is largely how the arm reads two documents plus three small ones. RU n = 35
is ABOVE the w1 clean-tier n = 20 it replaces, so §10's "materially below 20" clause does not fire.
**Beside the report-only EN row (Rev 4):** EN 85 = undegraded real image-only PDFs labelled `real_clean` — not synthetic
scans, and cleaner than the light tier (no simulator noise, skew, blur or bleed); floor-saturated in w1 on the non-figure
clean tier (EN median CER 0.0000 → 0.0000, n = 30, 17/30 → 20/30 pages at exactly 0); 0 EN synthetic light/medium pages
are ingested in `km`. 45 of the 85 are RFC 5246; 3 EN pages carry < 100 characters and 15 < 500 (RU minimum 229). Report-only. A p90 gate for
EN (which does separate, 0.047 → 0.095) is **NOT AVAILABLE this round**: the OCR leg emits no
quantile-shaped key that a bound could read, so option B needs a new emitted metric AND a new bound.
**Probe.** `ceiling_probe ocr-clean`, reading `<inc>/tier2/ocr.json` `pages[]` under that filter,
through `ocr_arm._median` (the SAME function the scorecard's cell comes from), reconciled at 1e-9
against `by_language[ru][clean_nonfigure_median_cer]`. It **REFUSES any other `metric` by name** —
the withdrawn `clean_tier_median_cer` above all — and REFUSES an `ocr.json` whose `packs_detail[]`
shas do not equal `[meta].ocr_pack_sha256`.
⚠ **A w1-era `ocr.json` carries no `clean_nonfigure_*` cell at all**, so this ceiling is computable
ONLY from the incumbent's own 1b OCR leg.
*Enforced by:* `bars.Bound.languages` (out-of-set languages render `status = "report"`, never `breach`,
never `condition`, never counted by `scorecard._verdict`); `bars.load`'s refusal of UNKNOWN `Bound`
keys (so a typo `language = ["ru"]`, or a build without the field, cannot silently gate EN).

### 1.6 `[tier2].ocr_empty_output_pages`

**Form.** `abs-max`, `bound = 0`, `tolerance = 0` (abs-max carries tolerance 0 always).
**(a)** Total abstention. **(b)** None material — the mechanism is an alnum count, a NON-MODEL
mechanism. **(c)** Floor 0, reached by both w1 arms. **(d)** n/a — a tripwire.
**Probe.** `ceiling_probe ocr-empty`, value `0.0` (the achievable floor); the incumbent's own count is
printed. Refusal is INERT.
**`ocr_near_blank_pages` is ABSENT from this file** (decision 11): the property is sign-ambiguous, and
PREREG-e6 §4 item 3's prose (`abs-max` = the incumbent's count) is a RECORDED DEFECT. §11.

### 1.7 `[tier2].throughput_per_stream` and `[tier2].throughput_abs_floor`

**Form.** `throughput_per_stream`: `ratio-min` on `throughput.json.per_stream_tps_min` at
`streams == width == 8 × served engines` (the per-ENGINE cap, D-IMPL-216 — never 2×).
`throughput_abs_floor`: `abs-min`, `bound = 46.5` tok/s/stream, pinned from `km.toml:699`
`min_decode_tps = 46.5`, carried ALSO as the bare `[tier2].min_decode_tps` scalar — ONE number, TWO
readers; `bars.load` refuses a file where they disagree and `require_pinned` refuses a pin carrying the
bound without the scalar.
**(a)** Decode speed of the weights (27B dense vs 35B-A3B).
**(b)** The vLLM BUILD (w1 read 171.0 @16 on `0.11.2` against 84.6 on `0.19.1rc1` — a named confound);
FP8 kernels; the co-resident OCR engine on gpu-b; dispatcher width.
**(c)** *1b, computed at the pin (S73, `ceiling_probe throughput`): the incumbent's `per_stream_tps_min` at 16 streams is 148.313 tok/s (§14; the 46.5 floor stands).* For `throughput_abs_floor`, the incumbent's own `per_stream_tps_min` is the ceiling of any
floor worth pinning (a floor above it fails the BASELINE) — computed by the probe at the pin.
For `throughput_per_stream`, **(c) is a RATIFIED POLICY ceiling, not a computed one** (S72 ruling 5
as amended): nothing in the incumbent's logs bounds a candidate's RATIO from above, so parity `1.0` is
the ceiling by owner ruling, and the bar is pinned at 0.5 / tolerance 0.0. Nothing at §13 step 8 fills
this cell — it is already answered here.
**(d)** Yes, but ONLY on one build — which is why the throughput leg is RE-READ inside 1b for both arms
after each soak, and why carrying w1's reading forward is forbidden.
**Probe.** `ceiling_probe throughput`. For `throughput_abs_floor` it emits the incumbent's
`per_stream_tps_min`. For `throughput_per_stream` it emits **`1.0` — PARITY — a CONVENTION, not a log
reading**: the highest ratio floor with a construct behind it, since a floor above parity asks the
candidate to BEAT the incumbent, which the incumbent's own logs cannot license. The body carries
`value_is_convention: true` (the only bar in the table for which it is true) and
`incumbent_per_stream_tps_min` beside it.
**OPEN — owner ruling owed [OPEN-5]:** ratify **parity (1.0) as the ratio ceiling, i.e. a POLICY
CONSTANT**, and pin the actual `throughput_per_stream` ratio bound (shipped INERT at `0.0`). Window 1
pinned 0.5; that number is not carried automatically.

**CLOSED (S72 ruling 5, 2026-09-06, as AMENDED by the owner the same day ~03:00Z, commit `018a4d75` — "stick with the
plan").** **Parity (1.0) is RATIFIED as the ratio ceiling — a POLICY CONSTANT**, not a reading off any
log, and `ceiling_probe throughput` keeps emitting it with `value_is_convention: true`.
**`[tier2].throughput_per_stream` is pinned at `bound = 0.5`, `tolerance = 0.0`, and it GATES.**
**The (c) cell above is recorded as a RATIFIED POLICY ceiling, NOT as a computed construct-validity
(c):** nothing in the incumbent's logs bounds a candidate's ratio from above, and the owner has ruled
that parity is the ceiling any speed-ratio bar may ask for. **§12 rule 5 is UNCHANGED** — at
`tolerance = 0.0` this row reads `ok` or `breach` and never `condition`, so
`[tier2].realcorpus_floor` remains the ONLY condition-capable row in this bars file and
`swap_with_conditions_max_breached_tier2 = 1` is untouched. (The Rev-3 draft briefly carried
`tolerance = 0.2` and recorded the resulting clash with §12 rule 5 as an open tension; **the owner's
amendment is that tension's resolution** and the 0.2 is withdrawn.)
⚠ **The bars-file edit (`throughput_per_stream` bound 0.5, tolerance 0.0) is made in the Rev-4 commit
by the controller, not at pin step 8** — the w1b pair is not frozen, and a POLICY CONSTANT known today
is not a derived number waiting on a reading. (`bars-w1b-ingestion.toml` ships the bound INERT at 0.0;
leaving the governing file disagreeing with this document for the whole incumbent run is the very
disagreement the header warns about. `[scope].metric_a_bound_rule` is already in that file.) This
document does not make the edit, and where the two disagree the bars file governs (see the header).
*Enforced by:* `scorecard._versions_read` / `_build_equality_why` mark BOTH throughput rows `unmeasured`
— i.e. WITHHELD — when the `build` value in `tier0.json`'s `versions` table (written by `tier0.engine_versions`, MACHINE-READ from each served engine's
`/version`) differs between the two arm records, or is absent/empty on either. The operator-typed
`attestation.vllm_build` remains a required key and a cross-check; **the equality that gates is on the
machine read.**

### 1.8 `[tier3].failed_jobs_max` and `[tier3].advisory_rate_delta_max`

**Form.** `failed_jobs_max = 0` (`abs-max`); `advisory_rate_delta_max = 0.05` (`abs-max` on |delta|).
Both GATE outright — `[verdict].tier3_flag_blocks_swap = true` makes either one a NO-SWAP on its own —
so `require_pinned` demands a `ceiling_probe` sub-table on EACH
(`[tier3.ceiling_probe.failed_jobs_max]`, `[tier3.ceiling_probe.advisory_rate_delta_max]`), written at
the pin with the values.
**(a)** Integration failures; the advisory share the strata-gate machinery emits.
**(b)** Strata-gate rows are synthetic-transfer readings (CLAUDE.md invariant 5); language tiers;
engine outages invisible to the census (OI-286 — mitigated by the latch, whose
`dispatch_alerts_coverage` flag is itself verdict-bearing).
**(c)** Both probes emit the ACHIEVABLE FLOOR of their quantity — `0.0` in both cases — never the
incumbent's own reading. w1 read 0 failed / +0.019 advisory.
**(d)** n/a — flags, not scores.
**Probe.** `ceiling_probe tier3`, reading `<inc>/tier3/census.json` (`totals.failed_jobs.total`
— `census`'s `km.jobs` `status IN ('failed','blocked')` roll-up — and `advisory_rate`) — **NOT `diff.json` `[X4]`**, which is written by `tier3-diff --arm <candidate>` and
does not exist when the probes run. The incumbent's rate, its claim count,
`one_claim_resolution_incumbent` and the extreme delta a candidate emitting no advisory claim would
produce are printed beside. Both refusals are INERT.
**An INCUMBENT-side tier-3 failed job WITHHOLDS rather than condemning.**

### 1.9 Bars that are PRESENT but never gated in 1b

`[tier1]`'s three floors (`gfail_fabricated_min_improvement`, `polarity_double_encoding_min_improvement`,
`collapse_new_binding_kinds_max`) are carried from w1 unchanged. **Tier 1 is NOT re-run in 1b**: the
keys are present because `bars._require` raises on a missing one, the rows render `None`, and a `None`
tier-1 row never blocks (`scorecard._partial_leg_reasons(None) → []`).

### 1.10 Bars DELIBERATELY ABSENT

`extraction_f1`, `resolution`, `contradiction`, `stability_jaccard` (the four W2 suites are not re-run),
`task_language_policy_violations`, and `ocr_near_blank_pages`. An OMITTED bound emits **no row at all**
(`scorecard._tier2` walks a fixed list and `continue`s on `bars.tier2.get(name) → None`) — the
"unmeasured rows withhold" path is for a bound whose declared FILE is missing or mismatched, not for a
missing bound. Omitting `task_language_policy_violations` still yields SWAP-PENDING-W2 through
`task_block.required`. `bars.inert_bounds` tolerates the omissions.
*Enforced by:* the §2.6 lane's test that a bars file WITHOUT the W2 bounds renders a scorecard with no
tier-2 suite rows and no withheld verdict; and by the requirement that the 1b template itself pass
`require_pinned` AND `scorecard.build` on a fixture run root.

---

## 2. The exploratory window-1 replay — the finding being REPLICATED

This is the prior, with its direction PRE-DECLARED. It is a w1 reading on the OLD serving build under
FIXED batches; **it is never compared with a 1b number.** Reproduced at HEAD by
`eval/reports/session-71/e6/prereg/xn_derivation.py` from both arms' frozen `scope/raw.jsonl`,
re-scored through the current scorer (`scope_probe.rescore`); every plan §2.1 figure reproduces exactly.

| reading — PINNED subset rule, covering aggregation | incumbent | candidate `qwen38-27b` |
|---|---:|---:|
| unscoped collisions (abs) | **103** | **0** |
| distinct-fact groups (abs) | 114 | 69 |
| scope-item claims (the per-100 denominator) | 1,938 | 1,771 |
| unscoped collisions per 100 | **5.3148** | **0.0000** |
| distinct-fact groups per 100 (the CEILING) | **5.8824** | **3.8961** |
| layerskip family, unscoped (abs), k = 5 | **99** | **0** |
| layerskip per replicate | 33 / 33 / 33 | 0 / 0 / 0 |
| all-family unscoped per replicate | 36 / 34 / 33 | 0 / 0 / 0 |
| `group_fragmentation_rate` | 1.000 | 1.000 |
| `discriminator_in_entity_rate` | 0.7178 (173/241) | 0.9083 (109/120) |
| metric B presence (anchored all / ≥ 1) | **115 / 123** = 0.934959 | 107 / 121 = 0.884298 |
| reference: PLAIN value inequality | 105 unscoped / 116 groups | 23 / 98 |
| reference: PAIRWISE aggregation | 103 / 114 | 1 / 70 |

**Pre-declared direction: candidate LOWER** on unscoped collisions, both per-100 and on the layerskip
family. Under the pinned rule that is **103 → 0 unscoped** and **99 → 0 layerskip**.

Two things this replay does NOT license, stated so they cannot be read out of it: (i) 99 of the
**INCUMBENT's** 103 sit on the layerskip family (Rev 4's "99 of the candidate's" was inverted); the
candidate's 22 plain-rule covid collisions are ONE value-form pattern (`0.25 mL/25 ug` vs `25 ug`) over
FOUR items, all merged by the subset rule. (ii) The candidate's zero is a stable zero on an UNSTABLE
emission set (its per-slot claim volume moves 5/5/19, 5/5/25, 10/10/34 across the same replicates), and
it was read under FIXED batches while 1b runs `--rotate`.

---

## 3. Metric A's denominator, value rule and aggregation (ratified, decision 3)

**Denominator (per 100).** **Scope-item claims** = claims emitted on non-control, non-anchor pack
items, pooled over the k replicates. On w1 that is 1,938 / 1,771. Rev 4's "grounded claims"
(2,222 / 1,933) is a DIFFERENT and larger population; the ceiling differs by ≈ 15 % between the two, so
the PREREG names one and the script computes it.

**Group key.** `km.claims.resolve._normalize_surface` (NFKC + casefold + non-word→space + collapse),
applied to entity AND attribute — the closest committed offline approximation to the production
identity plan, named as an approximation and never as the resolver. Raw surfaces would let wording
variance FRAGMENT groups and reward surface instability with no scope emitted. `group_fragmentation_rate`
(groups under the raw key ÷ groups under the normalised key) is REPORTED beside
`discriminator_in_entity_rate`; a large rate is itself the finding. Measured mover on w1: **0 % under
the pinned rule** (raw = normalised exactly), ≈ 2 % under the plain rule.

**Value rule — the numeric-token SUBSET rule.** Two values AGREE (are ONE fact) iff, after the scorer's
unit normalisation, the numeric-token multiset of one is a SUBSET of the other's, **both being
non-empty**; they DISAGREE otherwise. So `"0.25 mL/25 ug"` ⊇ `"25 ug"` is one fact, not a collision.

**Aggregation over a group of ≥ 3 values — COVERING.** A group AGREES iff ONE member's numeric-token
multiset covers every other member's. The alternative ("any pair disagrees") splits the one residual
candidate group `sc-028 dosage` and gives 1 unscoped / 70 groups instead of 0 / 69; both readings are
carried in §2 so the reader sees which convention buys what.

**The rule moves numerator AND ceiling together** — it merges 29 of the candidate's 98 distinct-fact
groups (ceiling 5.53 → 3.90 per 100) and, on the incumbent's side, 116 → 114 groups (5.99 → 5.88) with
105 → 103 collisions (5.42 → 5.31). **You are not shown only the flattering half.**
*Enforced by:* `scope_scorer.group_disagrees(..., aggregation=COLLISION_AGGREGATION)` with the
module constant `COLLISION_AGGREGATION = "covering"` PINNED in code, over `scope_scorer._submultiset`;
`scope_scorer._collision_counts` increments the unscoped count once per disagreeing scope-free GROUP,
which is why §7.2's operating table is read on an INTEGER lattice. The plain and pairwise readings are
always reported beside the pinned one.

**Reported beside metric A, never gated:** `discriminator_in_entity_rate`, `group_fragmentation_rate`,
`symmetry_conditional` with its ∅/∅ share, `emission_recall` (labelled "vocabulary agreement;
ceiling ≈ 0.1" — the OI-287 bar, withdrawn), the plain/pairwise reference readings, and the per-family
concordance between the pack and the OI-144 production ledger.

---

## 4. The median statistic and the quantile convention (pinned `[X1]`)

**Every GATED median cell is `statistics.median`** — the MEAN of the two middle values at even n — via
`ocr_arm._median`, which is the function each arm's own `by_language[L][clean_nonfigure_median_cer]`
comes from and the one `ceiling_probe ocr-clean` calls, so the bound is derived on the statistic the
scorecard reads.

**Every p75 / p90 REPORT cell is `sorted[int(p·n)]`** via `ocr_arm._quantile`.

The two conventions are NOT interchangeable at even n. On the w1 RU non-figure clean tier (n = 20) the
incumbent reads **0.007217 under `statistics.median` and 0.008252 under `sorted[int(0.5·n)]`**
(candidate 0.0060 vs 0.0061) — a delta of −0.0012 vs −0.0022, **a fifth of the 0.005 tolerance apart**.
EN (n = 30, 17 and 20 pages at exactly 0) reads 0.0000 either way, which is why the divergence was
invisible in earlier revisions. EN p90 likewise reads 0.042 interpolated and 0.047 under this
convention.

Window-1 non-figure-clean-tier reference table (frozen w1 logs; the exploratory prior, NOT the pinned
ceilings — those are regenerated by `ceiling_probe` against the incumbent's 1b logs):

| tier | n / arm | median inc → cand | p75 | p90 | max | pages at CER 0 |
|---|---:|---|---|---|---|---|
| EN | 30 | **0.0000 → 0.0000** | 0.0235 → 0.0235 | 0.047 → 0.095 | 0.909 → 1.834 | 17/30 → 20/30 |
| RU | 20 | **0.0072 → 0.0060** | 0.0305 → 0.0150 | 0.1206 → 0.1240 | 0.187 → 0.579 | 1/20 → 4/20 |

---

## 5. `[meta].ocr_pack_sha256` — the pack as a PRE-REGISTERED object

**Mechanism.** The 1b OCR leg takes `--ocr-pack <dir>[,<dir>]`; each arm records, per pack IN PACK
ORDER, the sha256 of that pack's `sample-manifest.jsonl` into `ocr.json` as
`packs_detail[].pack_sha256`. The bars file pins the same list in `[meta].ocr_pack_sha256`, **written
into this PREREG BEFORE the incumbent's OCR leg runs**, so the RULED light/medium gate population is
pre-registered rather than inherited from a code constant.

**Withhold rule, in full `[Z3]`.** The OCR rows are rendered `unmeasured` — WITHHELD — when the two
arms' recorded shas differ **FROM EACH OTHER**, or **from the pinned `[meta].ocr_pack_sha256`**, or
when **either arm's is absent**.
*Enforced by:* `ocr_arm.pack_sha256` / `resolve_packs` (writer side); `bars.Meta.ocr_pack_sha256` in
`require_pinned`'s non-blank set for schema-2 windows (a pinned file carrying an OCR bound and a blank
list is refused); `scorecard._tier2`'s cross-arm pack-sha withhold; `ceiling_probe ocr-clean`'s own
refusal on a mismatch. Schema-2-scoped `[Y4]` — w1's `ocr.json` records path labels only.

### The VALUE — **[OPEN-6] CLOSED in Rev 4** (the pack is built and merged; the Rev-3 text below is kept as the record)

**CLOSED in Rev 4 — the table below now carries the values.** *(Rev 3 read:)* **STILL OPEN at Rev 3.** The OI-288 flip ruling that blocked the build is CLOSED (option A, below), so
**the pack is being built by the S72 pack lane (worktree `agent-aaf872e46d6a8ed80`, target path
`eval/silver/ocr-1b-lightmedium/`)**; until that build lands the values
below are placeholders, and this file is NOT RUNNABLE:

| field | value |
|---|---|
| `[meta].ocr_pack_sha256` (per pack, in pack order) | `f9c1b60369c6df68c2023daa083acea81534e33380fc90e78fb04cc83e6fc406` |
| gate-pack RU pages (`n`) | 35 |
| gate-pack EN pages (`n`) | 85 |

**No number is invented for those cells here.** They are written into this file in a Rev 4 commit,
BEFORE the incumbent's soak starts and therefore before the OCR leg runs (§13 step 0).

**RULED, PENDING VERIFICATION (S72 ruling 9, 2026-09-06 ~03:20Z) — option A.** The owner ruled the
split: **fresh RU 35 / EN 85**, pack `eval/silver/ocr-1b-lightmedium/`, **seed 72**, **120 pages over
13 documents**, **all upright**, and **disjoint from `ocr-fable` + `ocr-fable-ru`**. Alternatives
**B** (56 pages, of which 21 re-transcribed) and **C** (ingest more synthetic light/medium documents
first) are RECORDED AS NOT TAKEN. The **EN concentration** — 45 of the 85 EN pages from `rfc5246` — is
ACCEPTED as a labelled concentration on a report-only stratum. **The placeholders above stay UNFILLED
at Rev 3:** the sha256 and the per-language n are written into them **in Rev 4, after the Fable
verification of the pack's numbers**. [OPEN-6] therefore stays OPEN and this file stays NOT RUNNABLE
until that verification lands.
**Rev 4 (2026-09-06 04:35Z (commit `2a2e34bb`)): VERIFIED and CLOSED.** The Fable verification recomputed the sha, the row counts
(120; RU 35 = light 28 / medium 7; EN 85 = `real_clean`), the 13 documents, the 113-page disjointness (0 ∩), the
120/120 `upright` column, the two blind trees and the byte-identical replay (`ocr-1b-pack-round1.md` §1,
`ocr-1b-pack-round2.md` §1); the pack is merged on main (`eb3e3b50`). `[meta].ocr_pack_sha256 = ["`f9c1b60369c6df68c2023daa083acea81534e33380fc90e78fb04cc83e6fc406`"]`
is written in `bars-w1b-ingestion.toml` in the same commit.

The pack build was BLOCKED on the OI-288 flip ruling (decision 6, §4 step 6 of the plan) — now ruled.
What IS known about the population it will be drawn from:

* **Gate pack = the LIGHT/MEDIUM population** (decision 1, RULED against the plan's recommendation).
  The corpus-representative page-weighted pack is a REPORTED stratum.
* **The gate pack contains ZERO misoriented pages.** The flip rate measured over all 535 light+medium
  corpus pages is 0.0000; the flip is confined to the severe tier (42 of 1,017 synthetic scanned pages
  = 4.13 %; 15.97 % of severe; 0 % of light/medium/heavy; no real scanned page touched). **The flip
  cannot move any GATED 1b bar.**
* **Reported stratum (a) = the EXISTING silver, EN 51 / RU 58, labelled BY TIER** (plan §3 — derived,
  owner to confirm here), so no second silver leg is bought for a stratum that gates nothing. Measured
  on that exact population: EN 51 pages, 0 misoriented; **RU 58 pages (light 17 / medium 3 / heavy 13 /
  severe 25), 13 misoriented = 0.2241 — and 13 of the 25 SEVERE pages, 0.52.**
* Per-language rule for the pack manifest: **source-document language**, applied to the SYNTHETIC scans
  only (manifest `language` is null for all 100 synthetic scan docs); real-scan pages are assigned by a
  per-document Fable language read recorded in the pack manifest, **never** by the manifest's `und`
  (the two largest real scan documents carry `language = "und"`).

**OPEN — owner ruling owed [OPEN-7]:** the OI-288 disposition — A (keep + label + fix
`render_scan_sim.py:851` `randomize=1 → 0` + persist the fallback record; regeneration filed against
E-final; RECOMMENDED), B (regenerate the 17 affected documents — ≈ 6–7 min of machine time, but 165
committed files key on the affected shas, including the RU silver pack, the T2 differential OCR gold,
the certified adjudication gold and canaries, and the two window-1 incumbent `tier2/ocr.json` files
inside the `e6-pin-w1-ingestion` tree), or C (an orientation pre-pass in km's OCR stage — out of
scope). **The pack build stays blocked until this is ruled.**

**CLOSED (S72 ruling 1, 2026-09-06) — option A.** The 42 misoriented pages are **KEPT and LABELLED**;
`render_scan_sim.py:851` `randomize=1 → 0` is fixed; the fallback record is **persisted into the
manifest**; and the 1b pack manifest carries an **`orientation` column**. **Regeneration (option B) is
FILED AGAINST E-final**, not done now. The pack build is therefore UNBLOCKED — [OPEN-6] is now the
only thing standing between this file and a runnable pre-registration.

**OPEN [OPEN-8] — PROPOSED CONTROLLER PRE-REGISTRATION, owner's veto** (a report-only stratum is the
controller's disposition; the proposal is LABELLED AND WITHHELD): the second, smaller call — whether the reported stratum's **RU
severe cell (13 of 25 misoriented)** carries a REPORTED reading at all, or is **labelled and
withheld**. A per-cell number out of that cell measures orientation as much as it measures the arm.

**CLOSED (S72 ruling 6, 2026-09-06) — the controller's proposal stands, owner agreed.** The reported
stratum's **RU severe cell is LABELLED AND WITHHELD**: no per-cell CER number is printed out of it on
either arm, and the label states why (13 of its 25 pages are misoriented, so the cell measures
orientation as much as it measures the arm). It gates nothing in either disposition — the gate pack is
the light/medium population and contains zero misoriented pages.

---

## 6. The scope run's `--seed` and `--rotate` (decision 2 — a FRESH k = 3 run on BOTH arms)

**`--seed` — PROPOSED VALUE `0`**, which is `scope_probe`'s own default and the seed window 1's batch
plan was built under (PREREG-e6 §1.2 rule 11: "stratum-homogeneous 4-batches by `(language, family)`,
seed-0 order"). **BOTH arms run the same `--seed`**, and it is recorded here so a second arm run under
a different seed is detectable.

**`--rotate` — REQUIRED on both arms.** `--seed` alone does NOT rotate composition:
`scope_probe.build_batches` groups by `(language, family)`, slices deterministically inside the group
and shuffles only the batch ORDER, so composition is seed-invariant and every replicate extracts the
same four items together. `--rotate` gives every replicate a fresh batch context — production's
condition — and is a **PURE FUNCTION of (item set, `--seed`, replicate index)**: no clock, no PID, no
set iteration order. Its per-stratum permutations are seeded from `_derived_seed` over
(stratum, the stratum's item ids, seed, replicate).
*Enforced by:* `scope_probe.build_batches_for_replicate` / `build_replicate_plans` / `_derived_seed`;
the arm writes a PER-REPLICATE plan list and a **COMBINED `batch_plan_sha256` over all k plans**, and
the cross-arm identity check (§0 / PREREG-e6 §0 item 7, exit 4) compares that single combined sha. A
rotation that is not seed-deterministic, or a second arm under a different seed, produces a different
combined sha and exits 4. `raw.jsonl`'s `kind:"plan"` row carries `{batch_plan_sha256, k, limit,
n_batches, width, batch_size, seed, rotate}`. **An ABSENT `seed`/`rotate` reads as the legacy
window-1 default (`seed 0`, `rotate False`) and MATCHES a request carrying those values** — by
design `[Y4]`, so that resuming a w1 run keeps working (`scope_probe.check_resume_plan`). What
separates a legacy plan from a rotated 1b plan is therefore the COMBINED `batch_plan_sha256`, which
differs: **a rotated 1b arm never matches a legacy plan row.** (Rev 1 said an absent key is "never a
match"; that is not what the function does.)

k = 3 replicates, `--rotate`, on BOTH arms. The incumbent runs FIRST on the restored production set (no
swap); bars are pinned; THEN the candidate. **Two serve swaps** (candidate in, incumbent back), paid
once for the whole window.

---

## 7. Metric A's X and N (decision 3) — pre-registered HERE, before the incumbent's 1b run

Source: `eval/reports/session-71/e6/prereg/xn-derivation.md` (lane E5, round 6 — the post-round-5 fold record is the revision quoted), whose every number is
produced by the committed, re-runnable `eval/reports/session-71/e6/prereg/xn_derivation.py`. **The
report PROPOSES; nothing is a bar until the owner rules the items below.**

**What the OI-144 ledger can and cannot do.** The ledger (74 open `hard` tensions pre-reset; 63 class B
= scope-omission/parameter family; 27 of the 63 model-attributable; 36 entity over-collapse, fixed by
D-IMPL-114 and not a model swap's to buy; over 130,016 claims) justifies the bar's **FORM** — a graded
per-100 reduction conjoined with a family bound — and **nothing else**. The family-concordance check
disproves any share transfer: `lng-ru` is 59 % of production's model-attributable burden and 0 % of the
pack reading; `layerskip` is 11 % of production and 96 % of the pack. **Decision 3's "ledger-derived"
is honoured for the FORM and for neither level, and this PREREG does not claim otherwise.**

### 7.1 X — PROPOSED as a RULE

> **X RULE: `[scope].metric_a_bound` = s × (the INCUMBENT's own 1b `metric_a.unscoped_collisions_per100`),
> with s = 0.40 pre-registered in writing NOW, before either arm runs.** The LEVEL is computed at
> `pinned_utc` from the incumbent's fresh reading and recorded here with its inputs.

* **s = 0.40 is a bare POLICY CHOICE**, pre-registered so it cannot be tuned after a reading is seen.
  Nothing measured makes it 0.40 rather than 0.3 or 0.5; the ledger shares (27/63 = 0.4286 etc.) are a
  **withdrawn historical note**, not a derivation. Under the construct-validity rule X's (d) cannot
  pick a level either: on w1 **any X in (0, 5.31] separates the arms**.
* **Why a rule and not a level.** A FIXED level makes the bar's strictness move with a (b) mover
  (serving build, batch rotation, placement) with nothing noticing: a fixed 2.1 is a **70 %** demand at
  a 1b incumbent of 3.0 per 100 and a **26 %** one at 8.0, and `require_pinned` fires nowhere in that
  range. The rule holds the DEMAND constant instead. What the rule buys is that the demand cannot drift
  with the incumbent's absolute level; whether the CANDIDATE's reading moves in proportion under
  rotation is **UNMEASURED**, so "the mover cancels in the ratio" is an assumption, not a measurement.
* **Resolution contingency, recorded now.** X is graded only while it demands more than ONE
  item-replicate of the defect. Below an incumbent of **≈ 0.77 per 100** the rule asks for less than
  one slot and the bar stops being graded; metric A's discrimination would then have to come from N and
  the conjunction. On w1 the incumbent reads 5.31, i.e. **≈ 6.9 slots** — far above.
* **w1 ILLUSTRATION ONLY, never a bar and never compared with a 1b number:** 0.40 × 5.3148 = **2.1259**
  per 100 = 41.2 collisions ≈ 6.9 item-replicates. The w1 candidate delivered 5.3148 − 0.0000, i.e.
  100 % — 2.5× that illustration.

**OPEN — owner ruling owed [OPEN-1]: the DEPARTURE.** Decision 3 says X is written BEFORE the
incumbent's 1b run. The RULE is written before; the LEVEL is computed at `pinned_utc` (plan §2.5
`[Y3]`'s window, with the candidate not yet run, so `[B3]` is untouched). **The owner must rule the
rule form explicitly.** If he refuses the departure, the alternative is to **pin a FIXED level now and
record §3.1's strictness band beside it**, where `require_pinned` at least refuses a level above the
incumbent's own reading.

**OPEN — owner ruling owed [OPEN-2]:** ratify **s = 0.40** (or 0.3 / 0.5) as the pre-registered policy
factor.

**[OPEN-1] CLOSED (S72 ruling 2, 2026-09-06): X is pinned as the RULE.** The owner ruled the RULE form
explicitly, and **the DEPARTURE from the literal wording of decision 3 is recorded with his ruling**:
decision 3's wording is that X and N "are written BEFORE the incumbent's 1b run" (plan Rev 8.2);
under the rule, the RULE and its factor are
written before (here, now) and only the LEVEL is computed at `pinned_utc` from the incumbent's own
reading, with the candidate not yet run (plan §2.5 `[Y3]`'s window, so `[B3]` is untouched). The
alternative — pinning a FIXED level today — is the RECORDED alternative NOT taken.

**[OPEN-2] CLOSED (S72 ruling 2, 2026-09-06): s = 0.40 is RATIFIED** as the pre-registered policy
factor. It remains a bare policy choice with nothing measured behind it (0.3 and 0.5 were equally
available); that is stated, not hidden.

**OPEN — owner ruling owed [OPEN-3]: the MECHANISM GAP.** Under the rule, `require_pinned` becomes an
**IDENTITY** on this bar — the bound is `s ×` the probe's own value, so a slipped decimal
(`0.04 × value`) or the wrong numerator (`0.40 × distinct_fact_groups_per100`) passes every check that
exists on main. CLAUDE.md requires every zero-tolerance gate rule to name a NON-MODEL mechanism, and a
table in a report is not one. **Three pieces are OWED and NONE is on main (verified at HEAD):**

| piece | what it is | state |
|---|---|---|
| pinned rule key | `[scope].metric_a_bound_rule = { s = 0.40, of = "metric_a.unscoped_collisions_per100" }` | **absent** — `bars.SCHEMA2_SCOPE_KEYS` / `_SCOPE_KEYS` must gain it, else `load` refuses the file |
| writer | `ceiling_probe metric-a` emits `derived_bound = s × value` beside `value` | **absent** — `bars._PROBE_KEYS` is exactly `{script, value, arm, utc}` and must gain it |
| verifier | `scorecard._verify_ceiling_probes` additionally refuses `metric_a_bound != s × value` within `PROBE_REL_TOL` — a real check, not an identity | **absent** |

**[OPEN-3] CLOSED (S72 ruling 2, 2026-09-06): the owner ruled that the three pieces are BUILT** — a
fixed level is NOT pinned instead. The table above is the Rev-2 record of the gap and is left standing
as written; **its "absent" column is superseded by this closure.** As pinned:

| piece | as built (mechanism lane; commit `29ec11bb` (merge of lane range `64527e93..185e5656` (13 lane commits on top of the S72 dispatch fix `64527e93`); Fable rounds 1–4, reports `eval/reports/session-72/e6/reviews/x-rule-mechanism-round{1,2,3,4}.md`)) |
|---|---|
| pinned rule key | `[scope].metric_a_bound_rule = { s = 0.40, of = "metric_a.unscoped_collisions_per100" }` in `bars-w1b-ingestion.toml`. Parsed strictly at `bars.load` (`bars._metric_a_bound_rule`: a table with exactly `{s, of}`, `s` a finite number in (0, 1], `of` = the pre-registered numerator, anything else `BarsInvalid`; and a SCHEMA-1 file carrying the key is refused at load — metric A is a schema-2 reading, so its rule cannot sit on a file no reader applies it on). It is a LEGAL schema-2 key and deliberately NOT a REQUIRED one — optional for every window, required for none — because w1's frozen `bars.toml` cannot gain a key to suit a reader. What is not optional is the PAIR: rule ⟺ probe `derived_bound`. |
| writer | `ceiling_probe metric-a`, on `[scope].metric_a_bound`'s probe only, emits `derived_bound = round(s × value, 6)` (`bars.derived_bound`, `bars.DERIVED_BOUND_DECIMALS = 6` — the rounding `xn_derivation.py --probe-json` has printed since lane E5, so writer, script and verifier agree at `PROBE_REL_TOL`) beside `value`, plus `metric_a_bound_rule_s` / `metric_a_bound_rule_of` as the record of what it applied. `s` is read from the WINDOW's bars file on every call, never a constant in the script; a rule whose `of` ≠ `[scope].metric_a_metric` is `ProbeRefused`. No rule ⇒ no `derived_bound`; the family bar and metric B never carry it. |
| verifier | `scorecard._verify_metric_a_bound_rule`, called from `_verify_ceiling_probes`: recomputes `round(s × probe.value, 6)` from the pinned file's own two numbers and WITHHOLDS, naming `[scope].metric_a_bound_rule`, when either the probe's `derived_bound` or the pinned bound is not that product (`math.isclose`, `PROBE_REL_TOL`, `abs_tol` 1e-12); it also withholds on a rule with no `derived_bound`, on a `derived_bound` under no rule, and on a rule whose `of` disagrees with `[scope].metric_a_metric`. **`[meta].deliberately_inert` is NOT an escape here**: naming `scope.metric_a_bound` inert is itself WITHHELD unless the probe's own reading makes `derived_bound` exactly 0 — i.e. unless the incumbent really read 0 (§7.1's X = 0 case) — so an inert declaration is checked against the probe rather than believed. Silent only for a schema-1 file and for a fixed-level pin carrying neither carrier. Not an identity: a slipped decimal (`0.04 ×`) and the wrong numerator both pass `require_pinned` and are WITHHELD here. |

> **THE PIN INSTRUCTION CHANGED with this closure.** At pin step 8 the controller copies
> `[scope.ceiling_probe.metric_a_bound].derived_bound` — the probe's own number — into
> `[scope].metric_a_bound` VERBATIM. `xn_derivation.py --probe-json` (the interim mitigation below)
> still prints the same product and may be run as a cross-check, but it is now the SECOND writer of
> that number, not the only one — and it REFUSES a probe record whose `s` disagrees with its own
> `S_CONVENTION`, so the two copies of `s` cannot silently diverge. **The bars file's `s` governs.**

**The mechanism lane's commit is `29ec11bb` (merge of lane range `64527e93..185e5656` (13 lane commits on top of the S72 dispatch fix `64527e93`); Fable rounds 1–4, reports `eval/reports/session-72/e6/reviews/x-rule-mechanism-round{1,2,3,4}.md`)**;
this PREREG is RE-READ against that sha before the Rev-4 commit, per §9's harness-commit rule — and
that re-read checks specifically that the lane's round-1 review folds are IN that sha: the schema-1
refusal at load, the `deliberately_inert` WITHHOLD, and `xn_derivation.py`'s `S_CONVENTION`
cross-check, which at Rev 3 sit in the lane's working tree uncommitted. Until
that sha is filled in, Rev 3 names a mechanism whose landing commit is not yet recorded — which is why
Rev 3 is still a DRAFT. **DISCHARGED at Rev 4 (2026-09-06): the re-read was done against `29ec11bb`; all three round-1 folds are in it — `bars._metric_a_bound_rule`'s schema-1 refusal at load, `scorecard._verify_metric_a_bound_rule`'s `deliberately_inert` WITHHOLD, `xn_derivation.S_CONVENTION` — verified by the Rev-4 records review (`prereg-rev4-round1.md` §1.3).**

**Interim MITIGATION, not a mechanism — the PIN-DAY LEVEL is read in TWO committed steps.** Rev 1
named a single `xn_derivation.py --run-root … --window … --arm …` call. That reader was **RETIRED**
(lane E5 rounds 4–5: it read `scope/scored.json` directly and verified NO provenance — a hand-edited
score with no log beside it printed a level at exit 0), and the Rev 1 runline now **fails at
argparse** (`unrecognized arguments`). What exists is:

```bash
# 1. the COMMITTED probe writes the record — it checks `[scope]` schema 2, that `scope/raw.jsonl`
#    sits beside the score, and that sha256(raw.jsonl) equals the score's recorded `raw_sha256`
python eval/tools/model_validator/ceiling_probe.py --run-root R --window w1b-ingestion \
  --arm incumbent --bar "[scope].metric_a_bound" > probe.json
# 2. the ONE step the probe does not do — the multiplication — on the probe's OWN recorded JSON
python eval/reports/session-71/e6/prereg/xn_derivation.py --probe-json probe.json
#    -> {value, s, derived_bound, derived_bound_in_collisions, scope_item_claims, window, arm,
#        probe_reads}
```

Step 2 REFUSES (exit 3) a record of another `script`; another `bar` (the FAMILY probe's value is a
constant floor and metric B's is a different scale); another `arm` than `incumbent`; a `window`
outside `common.WINDOWS`; a record whose `refusal_is_inert` is not `false`; a `value ≤ 0` (an inert
level); a missing `n` (the scope-item-claim denominator, without which the resolution contingency
above cannot be stated); a `reads` list carrying **no `raw.jsonl`** — that entry being the
probe's own evidence that the sha check ran; a record whose `metric` is not the pre-registered
numerator `metric_a.unscoped_collisions_per100` (re-pointing it at `distinct_fact_groups_per100`
is exit 3 — round-5 N1); and unreadable JSON or a non-numeric `value`/`n` (exit 3, never a
traceback — round-5 N2). So the "wrong numerator" of [OPEN-3] is caught by THIS level path today. **The probe record IS the provenance**: file it beside
this PREREG, and match its `raw_sha256` to `[meta].baseline_scope_raw_sha256` at the pin.
`scorecard._verify_ceiling_probes` re-runs step 1 at the sitting. **A controller running two scripts
is not a check, and this PREREG says so.** What [OPEN-3] lacked at Rev 2 — the bars-side carrier and the scorecard's
equality check — is BUILT (closure above); this two-step path is retained as the cross-check.

**The X = 0 edge case, pre-registered now** (the §7.1 contingency above covers a LOW incumbent, not a
zero one). If the incumbent's 1b `unscoped_collisions_per100` reads `0.0`, step 2 REFUSES it as
non-positive, and the level the rule would give — `0.0` — is exactly the SHIPPED INERT value of
`[scope].metric_a_bound`, so `require_pinned` refuses the pin unless the key is named in
`[meta].deliberately_inert`, at which point metric A's per-100 half gates nothing. **The
pre-registered response:** record the bar INERT BY NAME in `deliberately_inert` with the reading that
made it so; metric A's rule-3 term then rests on N alone, and the conjunction's silence penaliser
remains `realcorpus_floor`. **No level is invented to keep the bar alive**, and the round's reduced
discrimination is stated on the scorecard's record.

### 7.2 N — PROPOSED 6, with 3 recorded as an equally pinnable alternative

**N is a REPLICATION TOLERANCE on the candidate's observed w1 zero. It is NOT a 95 % bound and NOT
ledger-derived** — no ledger quantity enters it. (The ledger's LayerSkip row happens to be 3 production
tensions; that is a coincidence and is called out so no reader mistakes it for a derivation.)

**3 vs 6 is a POLICY CHOICE read in the CANDIDATE's unit, ON THE SCORER'S INTEGER LATTICE.** The
incumbent's defect is ITEM-deterministic, not slot-homogeneous — per replicate `sc-020` 0, `sc-024` 6,
`sc-021` 8, `sc-022` 8, `sc-023` 11 on 9/32/29/39/46 claims = **0.1875–0.2759 unscoped per claim** —
so the mean "6.6 per slot" describes no slot, AND those counts bound the arm that is NOT gated.
Applying that measured density to the CANDIDATE's own slot volumes (5,5,7 / 5,5,19 / 5,5,25 /
10,10,34 / 27,27,27) a reproduced defect reads **0.94–9.38** as an EXPECTATION — but the INSTRUMENT
reads a whole number: `scope_scorer._collision_counts` increments once per disagreeing scope-free
GROUP, and a group needs ≥ 2 claims carrying ≥ 2 distinct normalised values, so a slot of `c` claims
reads `⌊low⌋ … ⌈high⌉` capped by a **structural maximum of `⌊c/2⌋`**. The table below is that lattice
reading — `three_vs_six.verdict_counts` in the committed script, re-run at this fold:

| candidate slot claims (× slots) | reproduced count | in GROUPS (the scorer's unit) | structural max `⌊c/2⌋` | N = 3 | N = 6 |
|---:|---:|---:|---:|---|---|
| 5 (×6) | 0.94 – 1.38 | 0 – 2 | 2 | tolerates (**structurally**) | tolerates (**structurally**) |
| 7 (×1) | 1.31 – 1.93 | 1 – 2 | 3 | tolerates (**structurally**) | tolerates (**structurally**) |
| 10 (×2) | 1.88 – 2.76 | 1 – 3 | 5 | tolerates | tolerates (**structurally** — ⌊10/2⌋ = 5 < 6) |
| 19 (×1) | 3.56 – 5.24 | 3 – 6 | 9 | straddles (tolerates → fails) | tolerates |
| 25 (×1) | 4.69 – 6.90 | 4 – 7 | 12 | **fails** | straddles (tolerates → fails) |
| 27 (×3) | 5.06 – 7.45 | 5 – 8 | 13 | **fails** | straddles (tolerates → fails) |
| 34 (×1) | 6.38 – 9.38 | 6 – 10 | 17 | **fails** | straddles (tolerates → fails) |

**Totals on the lattice: N = 3 absorbs a reproduced defect on 9 of the 15 slots (7 of them only
structurally — the 5- and 7-claim slots cannot reach 3 groups), straddles 1 and fails 5; N = 6 absorbs
it on 10 (9 of them structurally — the 10-claim slots cannot reach 6 either), straddles 5 and fails
NONE. So the NON-structural tolerates are 2 (N = 3) against 1 (N = 6): N = 6's gain over N = 3 is
smaller than the totals suggest. Neither is a bright line** — the verdict
on a reproduced defect depends on the slot's claim volume, which is why N is defensible only as the
SECOND term of a conjunction whose first term (X) is graded.

**Two of N = 3's "tolerates" are STRUCTURAL, not density results:** the 5- and 7-claim slots cannot
read more than 2 and 3 groups whatever the model does, so seven of the fifteen slots tolerate N = 3
for a reason no model property supplies. That structural maximum is the (c) ceiling under the
CANDIDATE's real emissions, and it says the low-volume slots are close to uninformative about either N.

> **Footnote — the RETIRED fractional tally.** Rev 1 quoted the pre-lattice reading, which compared a
> FRACTIONAL expectation with an INTEGER bar and manufactured verdicts the instrument cannot produce
> (3.56 > 3 read "fails" where the realised count 3 passes): **N = 3 → 9 tolerate / 0 straddle /
> 6 fail; N = 6 → 10 / 4 / 1**. The committed script still emits it, as `verdict_counts_fractional`,
> expressly "so the two are visibly different". **"N = 6 fails on the highest-volume slot" was a
> rounding artefact and is WITHDRAWN**; so is "N = 3 fails on 6".

**Beside it, the INCUMBENT's own unit** (`three_vs_six.incumbent_unit` — **not** the unit the bar is
read in, since these are counts on the arm that is not gated, at 29–46 claims per slot): of the
incumbent's non-zero slot values, **6 fails N = 3 only; 8 and 11 fail both.**

`−ln(0.05) = 2.9957` bounds the Poisson MEAN given zero observed, **not a fresh run's COUNT**: at that
mean `P(count > 3) = 0.352` (so N = 3 carries ≈ 65 % coverage, not 95 %) and `P(count > 6) = 0.033`;
`P(> 3) = 0.019` at a true rate of 1 per run. **The Poisson model does not fit these data** (the
reading is item-deterministic), so the coverage table is an *as-if* number, recorded and NOT a reason.
A non-parametric bootstrap over the 15 slots is degenerate at a zero count (p95 = 0, 100 % of resamples
= 0): recorded, not used.

**PROPOSED N = 6**, carried by one measured consideration (on the lattice it tolerates the 19-claim
slot outright and STRADDLES the 25–34-claim slots where N = 3 fails outright, so it fails NO slot
outright, on an arm whose per-slot volume already moves 5 → 34 within the run) and one unmeasured one (batch rotation can only ADD ways to mint a collision; size unknown).
**N = 3 is an equally recordable pin on the same tables** if the owner reads the defect as strictly
deterministic; lane E5 records no objection. **N = 0 is not proposed** — one unlucky item-replicate
under a protocol never run would fail a model indistinguishable from the w1 candidate.

**Read `n.replicate_slots_dropped` beside N** — a dropped slot lowers the count mechanically.

**OPEN [OPEN-4] — PROPOSED CONTROLLER PRE-REGISTRATION, owner's veto** (decision 3 makes N the
controller's to derive and the owner's to see): **N = 6 is pre-registered**; **N = 3** is recorded as
the equally pinnable alternative on the same tables. If the owner is silent, 6 stands.

**CLOSED (S72 ruling 3, 2026-09-06): N = 6 STANDS** — the owner did not veto the controller's
pre-registration ("Agree"). **N = 3 is recorded as the equally pinnable alternative** on the same
lattice tables, NOT taken. ⚠ The §1.2 caveat is unchanged by the ruling: **no committed mechanism can
contradict a pinned N** — its defence is this written pre-registration plus the scorecard's rating
term.

---

## 8. The margin / derivation RULES

Each rule below is pre-registered NOW; only its numeric OUTPUT is written between the incumbent's last
leg and `pinned_utc`.

### 8.1 Metric B — one-sided 95 % Wilson lower bound

> **`[scope].metric_b_bound` = the one-sided 95 % WILSON score lower bound at
> `n = metric_b.n.labels_anchored_ge1_replicate` of the INCUMBENT's 1b `scope/scored.json`** —
> equivalently, the incumbent's point estimate minus the Wilson margin. **n is the metric's OWN
> denominator, a count of LABELS anchored in ≥ 1 replicate — not a count of replicate pairs `[X7]`.**
> **APPLIES ONLY when the incumbent's `n.replicate_slots_dropped == 0`.**

If a slot was dropped, the incumbent's point estimate — and therefore the bound — is mechanically
easier (a label anchored in one replicate reads 0.0 with a dropped slot), so the rule is **not applied
unadjusted**: the controller records the dropped-slot count and either re-runs the incumbent leg or
pins the bound with the deficit stated. Wilson rather than the normal approximation because the point
sits near 1.0; **Clopper–Pearson is the recorded conservative alternative** (≈ 0.0025 wider at these n).

Illustrated on w1 (fixed-batch, **OFF the 1b scale, never compared with a 1b number**): incumbent
115/123 = 0.934959 → bound **0.888229** (margin 0.046731); CP bound 0.885707. Operating
characteristics: 0.888229 × 121 = 107.48, so **108 passes and 107 fails**, and an arm of EQUAL quality
fails with probability `P(Bin(121, 0.934959) ≤ 107) = 0.026`. **"One-sided 95 %" describes the
INCUMBENT's interval, not the two-arm comparison.**
*Enforced by:* `ceiling_probe metric-b` writes the value; `bars._probe_refusals` under `require_pinned`
refuses a bound above the incumbent's own point estimate; `scorecard._verify_ceiling_probes` re-runs
and re-compares.

**OPEN [OPEN-12] — PROPOSED CONTROLLER PRE-REGISTRATION, owner's veto.** The interval FAMILY is the
controller's derivation choice (decision 3; plan §2.1 pre-registers "a one-sided 95 % binomial lower
margin at the label n"), so **Wilson at 1× the margin is PRE-REGISTERED and stands if the owner is
silent**; Clopper–Pearson (≈ 0.0025 wider at these n) is the recorded conservative alternative. The
owner may instead direct **2 × the Wilson margin** — a fail then needs ≈ 2 labels of real difference —
with the loss of power recorded.

### 8.2 `realcorpus_floor` — the bootstrap rule as the probe implements it

Unit = **the CHUNK**; `B = 2000` resamples; seed = **20260905** (the probe's `DEFAULT_SEED`, RECORDED in
the output and therefore in the pin); the source is `<inc>/tier2/realcorpus-matched.jsonl`, the per-fact
match vector, and the probe REFUSES a row set that collapses distinct chunks into one bootstrap unit.
The emitted `value` is `1.0 − incumbent_recall` (semantics A); the SD, q2.5, q97.5, seed and B are
report-only `unpaired_level_noise_*` keys. A **non-default seed makes the reading `pin_eligible: false`**.
The probe additionally REFUSES a vector that is not a real leg's: no `_header` row, a header whose
`kind` is not `realcorpus_leg.MATCHED_HEADER`'s, or any extra truthy header key (how a SYNTHETIC or
fixture vector declares itself) — §1.4. See **[OPEN-11]** (settled as (A); (B) recorded as rejected).

### 8.3 The tier-3 flags' rule

Both `[tier3]` bars are CEILINGS that gate on their own, so `require_pinned` demands a `ceiling_probe`
sub-table on each and refuses a bound BELOW its probe value. **The probe emits the ACHIEVABLE FLOOR of
the quantity (0.0 in both cases), never the incumbent's own reading** — emitting the incumbent's
reading would make the bars unpinnable. Read from `tier3/census.json`, never `diff.json`.

### 8.4 Throughput — the parity convention

`throughput_per_stream`'s probe value is **1.0, PARITY — a CONVENTION, flagged `value_is_convention:
true`**, and the only such value in the table. Nothing in the incumbent's logs bounds a candidate's
ratio from above; parity is the highest ratio floor with a construct behind it. **This is a POLICY
CONSTANT and is offered for ratification — see [OPEN-5].** `throughput_abs_floor`'s probe value is the
incumbent's own `per_stream_tps_min` (a floor above it fails the baseline).

---

## 9. The serving soak (decision 4) — `--minutes 120`, and its THIRTEEN refusals

**Pre-registered load: `--minutes 120`, `--extract-width 16`, `--ocr-width 8`, over TWO served extract
engines.** Extract goes through `common.extract_batch` (the production
`km.claims.extract.extract_chunks` path, cache-busted) over the scope pack's items, `--limit`-cycled;
OCR goes through `ocr_arm.transcribe` (production's escalate-once policy) over the OCR packs' pages.
**No DB writes, and exactly ONE file under the arm directory: `<run-root>/<window>/<arm>/soak.json`** —
a soak that dropped a `raw.jsonl` would make its own arm permanently unregisterable (`arm-register`
exit 6). The soak runs BEFORE tier 0 and `arm-register`; `arm-register` is the only slot between tier 0
and the first leg.

Plan §2.6 `[W3]` pins THREE refusals. Fable review rounds 1–3 of lane E2 showed each of the three reads
PASS on a serve that did not hold, so `soak.soak_refusal` implements **THIRTEEN**. They are restated
here because the artefact's evidence claim is only as wide as the door:

| # | refusal | the case the triad passes |
|---|---|---|
| 1 | `soak.json` absent | plan `[W3]` |
| 2 | malformed (missing / NaN / **`Infinity`** / negative / wrong-typed `minutes`, `minutes_under_load`, `requests.errors`, `dispatch_engine_down_count`, required keys) | an unread number is not a passing number. **`Infinity` is the one that reads as a number and is not one:** Python's JSON dialect parses the bare literal, and `inf + 1e-9 < 120.0` is False, so `minutes_under_load: Infinity` cleared refusal 4 as "very long" rather than "unread". `soak._bad_number` refuses it — landed at the session-71 lane-E merge (`e65b0fc3`) |
| 3 | `exit_reason != "completed"` | a Ctrl-C at 121 min otherwise passes on duration alone, daemon threads still in flight |
| 4 | **`minutes_under_load`** shorter than the pre-registered `--minutes` — **the gated duration is the HELD span, not wall clock** | wall `minutes` = requested + drain tail, and the tail GROWS with degradation: `--minutes 100` against a serve whose last requests hang 20 min records 120.4 and clears a 120-minute bar |
| 5 | `dispatch_engine_down_count != 0`; **`null` (unread) counts as a refusal** | `null` is written when the dispatcher's audit mirror never proved it flushed |
| 6 | `dispatch_engine_down_journal_lines > dispatch_engine_down_count` | the journal line is synchronous, the audit row mirrored on a 60 s tick with a 60 s backoff. Journal SILENCE (`null`) never refuses; journal DISAGREEMENT does |
| 7 | `requests.errors != 0` | a WEDGED serve returns gateway 408s — <500, which RESET the dispatcher's failure run — so it records 0 down while answering nothing. `errors` counts failures AFTER the client's retry ladder |
| 8 | `extract_width < 16` or `ocr_width < 8` | before this the widths were operator flags never compared: `--extract-width 1 --ocr-width 0` wrote a PASSING artefact under a withhold text asserting 16+8. **16 and 8 are hereby pre-registered** (`soak.REQUIRED_EXTRACT_WIDTH` / `REQUIRED_OCR_WIDTH`) |
| 9 | `requests.extract == 0` (and `requests.ocr == 0` when the required OCR width > 0) — an APPLIED-LOAD floor, not a throughput bar | `minutes_under_load` on the completed path is the requested span echoed back; the request tally is the ONLY evidence the load was applied |
| 10 | `attested_extract_engines < 2`, the count **DERIVED from the dispatcher snapshot** | with km-extract-2 down, `--aliases km-extract-1` clears both exit-3 doors and 16-wide is a queue 8 deep behind one engine's cap — a soak of a different machine. **2 is hereby pre-registered** (`soak.REQUIRED_EXTRACT_ENGINES`) |
| 11 | `threads_ended_before_deadline != 0` | 15 of 16 extract threads dying in minute 1 left an artefact reading "width 16, held 120 min, 0 errors" |
| 12 | `attested_extract_aliases` malformed, or a count that does not match the engines it names | a record claiming two engines while naming one is not a record of the serve |
| 13 | an engine in `engine_identity_before` unserved BEFORE or AFTER the load, or whose `served` / `weights` / `max_model_len` / `build` moved across it | a serve restarted at minute 60 is invisible to every other door: `DISPATCH_ENGINE_DOWN` needs three consecutive `error`/≥500, a dispatcher restart resets `app.state.down` and loses queued alerts, and the retry ladder absorbs the gap. Read at BOTH ends, `km-ocr` included |

Malformity is checked BEFORE duration and duration before the count, so the message names the first
thing wrong rather than a consequence of it.

**The engine-down count is read from PRODUCTION `km.audit_log` by PRIMARY KEY** (OI-201): the soak
brackets itself with two O(1) `SELECT max(id)` reads and counts inside that pkey range under a bounded
subquery (`LIMIT 1000`), `SET LOCAL statement_timeout = '5s'` and a conservative `work_mem`, read-only,
in one short transaction, filtering `action = 'dispatch.alert'` and
`ref->>'kind' = 'DISPATCH_ENGINE_DOWN'`. **No index covers `(action, ts)`** — a `ts`-bounded `count(*)`
would be a sequential scan of the whole audit log. The count is TOTAL (engines outside the attested set
included — the box moved under the measurement), and `dispatch_engine_down_events` (`{id, ts, engine}`)
names WHICH engine and WHEN. **The audit read WAITS for the mirror**: after the drain the soak polls
≤ 180 s for a `dispatch.snapshot` row above the drain mark (snapshot and queued alerts are written in
ONE transaction) before reading `end_id`; unconfirmed ⇒ `dispatch_engine_down_count: null` ⇒ refusal 5.
Recorded as `audit_mirror_confirmed` / `audit_mirror_wait_s` / `audit_mirror_error`. The
`journalctl -u km-dispatch.service` count over the same window is a SECOND witness.
`--aliases` is the ATTESTED extract set, not the loaded one: the CLI REFUSES (exit 3) an `--aliases`
narrower than the dispatcher's served extract set, a repeated alias, or a name the dispatcher does not
report as an extract engine.

*Enforced by:* `soak.soak_refusal` + `soak._identity_refusal` — **ONE door, not two.**
`arm-register` no longer carries a private copy of these semantics: the copy was DELETED at the lane
merge (the two had drifted once), and `arms._soak_refusal` now calls `soak.soak_refusal` **BY NAME**
through a lazy import past the `soak → ocr_arm → arms` cycle, with an E3 test asserting that
identity. `soak.REFUSAL_FIXTURES` therefore pins THAT door's own verdicts — and, through
`test_refusal_fixtures_cover_every_refusal_this_door_has`, that every refusal branch in its AST has a
case behind it, so a refusal added without a fixture fails a test. What still spans the two lanes is
the WRITER: `arms._soak_binding_refusal` reads `window`, `arm` and
`engine_identity_after[alias]["weights"]` off `soak`'s output, and a rename of one of those fails
`test_the_writer_stamps_every_key_arm_registers_doors_read`. `scorecard._soak_block` / `require_soak`
withholds tier 0 (schema-2 windows only). `--soak-minutes` is REQUIRED at `arm-register` for a
schema-2 window, REFUSED for `w1-ingestion`, must be positive and finite, and is RECORDED on the arm
as `soak_minutes`.

⚠ **The harness commit this section was written against.** Rev 2 was verified against the WORKING
TREE of session 71, in which the round-4/5 folds of lanes E1 (`ceiling_probe.py`), E2 (`soak.py`) and
E3 (`arms.py`) are **modified and NOT yet committed**. Two claims above hold only on that tree:
refusal 2's `Infinity` (`soak._bad_number`, round-4 F1) and §1.4's realcorpus `_header` refusal
(round-4 F1). **Rev 3 must record the harness commit sha that lands those folds and be RE-READ
against it** — a pre-registration that names a mechanism only present in an uncommitted diff is the
D-IMPL-191 defect class one step removed.
**Rev 3 (2026-09-06):** those folds landed in session 71's lane-E merge, and the sha to be recorded
here — together with the [OPEN-3] mechanism lane's — is
**`29ec11bb` (merge of lane range `64527e93..185e5656` (13 lane commits on top of the S72 dispatch fix `64527e93`); Fable rounds 1–4, reports `eval/reports/session-72/e6/reviews/x-rule-mechanism-round{1,2,3,4}.md`)**. The Rev-4 commit that closes
[OPEN-6] is the one that must carry the filled sha and the re-read; **until then this rule is NOT
discharged**, which is one reason the file is still a DRAFT. **DISCHARGED at Rev 4 (2026-09-06): the re-read was done against `29ec11bb`; all three round-1 folds are in it — `bars._metric_a_bound_rule`'s schema-1 refusal at load, `scorecard._verify_metric_a_bound_rule`'s `deliberately_inert` WITHHOLD, `xn_derivation.S_CONVENTION` — verified by the Rev-4 records review (`prereg-rev4-round1.md` §1.3).**

**OPEN — owner ruling owed [OPEN-9]:** refusals **3, 6, 7, 8, 9, 10, 11, 12 and 13** are an AMENDMENT
to the plan's `[W3]` triad. The owner **ratifies them as written, or narrows any of them** — and if any
is ruled out of scope, that ruling (not silence) belongs here and the scorecard's withhold text must be
narrowed to match.

**CLOSED (S72 ruling 4, 2026-09-06) — option A: ALL THIRTEEN REFUSALS ARE RATIFIED AS WRITTEN.**
Nothing is narrowed, so the scorecard's withhold text stands unchanged. The ratified door is exactly
the thirteen-row table above, restated here as the amendment record requires
(`eval/reports/session-71/e6/lanes/e2-soak-prereg-amendment.md`, ratified as written):

1. `soak.json` absent. 2. malformed (missing / NaN / `Infinity` / negative / wrong-typed `minutes`,
`minutes_under_load`, `requests.errors`, `dispatch_engine_down_count`, required keys).
3. `exit_reason != "completed"`. 4. `minutes_under_load` shorter than the pre-registered `--minutes`
(the gated duration is the HELD span, not wall clock). 5. `dispatch_engine_down_count != 0`, `null`
included. 6. `dispatch_engine_down_journal_lines > dispatch_engine_down_count`.
7. `requests.errors != 0`. 8. `extract_width < 16` or `ocr_width < 8`. 9. `requests.extract == 0` (and
`requests.ocr == 0` when the required OCR width > 0). 10. `attested_extract_engines < 2`, derived from
the dispatcher snapshot. 11. `threads_ended_before_deadline != 0`. 12. `attested_extract_aliases`
malformed or a count disagreeing with the engines it names. 13. an engine in `engine_identity_before`
unserved before or after the load, or whose `served` / `weights` / `max_model_len` / `build` moved
across it.

**Refusals 3 and 6–13 are hereby pre-registered as the amendment to plan `[W3]`'s triad**, with
`soak.REQUIRED_EXTRACT_WIDTH = 16`, `REQUIRED_OCR_WIDTH = 8` and `REQUIRED_EXTRACT_ENGINES = 2` as the
values the door compares.

**OPEN — owner ruling owed [OPEN-10]:** **no one-engine waiver is pre-registered.** A one-engine soak
passes only if a caller lowers `REQUIRED_EXTRACT_ENGINES`, which is what an owner waiver looks like in
code. **As of 2026-09-05 the 1b window cannot open**: during lane E2's own dry-runs the dispatcher
raised `DISPATCH_ENGINE_DOWN` for km-extract-2 at 15:46:39Z (gpu-b, the session-69 pattern exactly),
and at 17:21Z the gateway still returned `Connection error` for it while km-extract-1 (`/version`
`0.27.1+93523f72.dev` — the serving build has moved again) and km-ocr answered. **BOTH extract engines
must hold a 120-minute soak before the window opens** (OI-289, owner-owned). Either the serve is fixed,
or the owner records a waiver here with its reason.

**CLOSED-ON-EVIDENCE (S72 ruling 8, 2026-09-06) — option A. NO ONE-ENGINE WAIVER IS RECORDED.**
`soak.REQUIRED_EXTRACT_ENGINES` stays at 2; nothing lowers it.

**The serve, as described by the owner and recorded here VERBATIM:** `vllm/vllm-openai:v0.28.0`
official image, torch 2.13 cu130 on host driver 595.71 / CUDA 13.2, MTP `num_speculative_tokens` 4,
`--language-model-only`, `--trust-remote-code`, FlashInfer auto-selected, kv fp8, `max_model_len`
65535, `max-num-seqs` 8, gpu-mem 0.50; OCR: Qwen3-VL-8B-Instruct 32768 / 0.40 / fp8.

**The evidence this item closes on** is today's 120-minute STABILITY soak at
`/home/user/soak-bisect/20260906T0229Z-stability/e6/w1b-ingestion/stability/soak.json`, started
**02:29Z**, which must pass all thirteen refusals of §9. **VERDICT, recorded in Rev 4 from the artefact: PASS.** `exit_reason = "completed"`, `minutes_under_load = 120.0` (wall `minutes = 122.2979`, started 02:29:37Z, ended 04:31:55Z), `extract_width = 16`, `ocr_width = 8`, `attested_extract_engines = 2` (`km-extract-1`, `km-extract-2`), `dispatch_engine_down_count = 0` (`dispatch_engine_down_journal_lines = 0`, `audit_mirror_confirmed = true`), `requests.errors = 0` (`by_status.ok = 2903`; extract 2274, OCR 629, OCR escalations 78), `threads_ended_before_deadline = 0`; `soak.soak_refusal(body, 120.0)` → None and `_identity_refusal(before, after)` → None (all thirteen refusals PASS); no `NVRM: Xid` on the GPU host across the span (NOT a soak.json field: the controller's `dmesg -T | grep -ci xid` over SSH on gpu-host at 04:33Z read 0, against 5 such lines in `/var/log/kern.log*` for 08-30..09-05 — OI-289). Copied into the repo as `eval/reports/session-72/e6/stability-soak/soak.json` (sha256 `56835c5a…`). The official
step-2 soak is run only after this Rev-4 commit (standing authorization, owner ~03:00Z S72); had the verdict been
anything else, this item would have been RE-OPENED here and the window kept shut.

**The stability soak is EVIDENCE, not the door.** The **step-2 soak in the OFFICIAL run root remains
the `arm-register` door** for each arm (§13 steps 2 and 4): a soak run outside that root, or before a
re-serve, is refused by `arms._soak_binding_refusal` (exit 7).

**The machine-read identity the doors compare** — refusal 13, tier 0 and `arm-register` compare THIS,
not the prose above. Echoed from the stability soak's `engine_identity_before` / `_after` in the Rev-4
commit; the expected values, from the revision-1 soak of the same serve, are noted beside each cell so
a disagreement is visible rather than absorbed:

| cell | Rev-4 value | expected |
|---|---|---|
| `build` — `km-extract-1` / `km-extract-2` / `km-ocr` | `0.28.0` / `0.28.0` / `0.28.0` (before AND after; `engine_served = true` ×3) | `0.28.0` on all three |
| `weights` — both extract engines | `["Qwen/Qwen3.6-35B-A3B-FP8"]` on both, before AND after | `Qwen/Qwen3.6-35B-A3B-FP8` |
| `max_model_len` — both extract engines | `65535` on both, before AND after (km-ocr `null`) | `65535` (km-ocr reads `null`; its identity is `build` alone) |

**The serve is now PINNED.** "Any change" means any change to THAT BLOCK as much as to the prose —
image, build, MTP setting, flags, kv dtype,
`max_model_len`, `max-num-seqs`, memory fraction, or the OCR weights/settings above — **voids the
evidence: redo the soak and redo the legs.**

---

## 10. The gate pack's per-language n — **OPEN**

**OPEN — owner ruling owed [OPEN-6, second half] — BEFORE THE INCUMBENT'S OCR LEG:** the pack is not built (§5), so **the per-language n
it actually holds is OPEN and this PREREG states it before the incumbent's OCR leg.** What binds it:

* **RU feasibility ceiling ≈ 56 pages** on the RULED light/medium population — 1 real scan page
  (GOST-34.12) + ≈ 55 synthetic light/medium reachable via `source_sha256`. So **RU clean n ≤ ≈ 56**.
* The **≥ 120-page Fable-silver leg (decision 7, APPROVED)** targets the GATE pack, and under that
  ceiling it is **mostly EN unless MORE RU light/medium pages are generated** (the scan-sim can render
  them; that is a scope call, not an inventory fact). **The split is NOT settled** — it is the second
  half of [OPEN-6], and it must be settled in **Rev 4**, before the incumbent's OCR leg.
* Existing silver is EN 51 / RU 58; the REPORTED corpus-representative stratum reuses it labelled BY
  TIER, so no second silver leg is bought for a stratum that gates nothing (derived — owner to confirm).
* **If RU lands materially below the w1 clean-tier n = 20 it replaces, this PREREG says so beside the
  gated RU row.**

**CLOSED in Rev 4 (2026-09-06, S72 ruling 9).** The OI-288 blocker is ruled ([OPEN-7], option A); the pack was built
by the S72 pack lane and MERGED on main (`eb3e3b50`; Fable rounds 1–2, `eval/reports/session-72/e6/reviews/ocr-1b-pack-round{1,2}.md`;
lane report `eval/reports/session-72/e6/lanes/ocr-1b-pack-build.md`): gate-pack **RU n = 35** (light 28 / medium 7),
**EN n = 85** (`real_clean` 85), 120 pages / 13 documents / seed 72, and `[meta].ocr_pack_sha256` = `f9c1b60369c6df68c2023daa083acea81534e33380fc90e78fb04cc83e6fc406`
(sha256 of `eval/silver/ocr-1b-lightmedium/sample-manifest.jsonl`; recomputed by the reviewer both rounds; the draw
replays byte-identically). Written here in the Rev-4 commit, BEFORE the incumbent's soak and therefore before the OCR leg.

---

## 11. Report-only rows (decisions 8, 9, 10, 11) — named here so they cannot become bars

* **Typed tensions (decision 8) — the DIRECTION stays OPEN.** The D-IMPL-191 demonstration for metric A
  is "unscoped distinct-fact collisions in the scope logs predict minted **NON-`scope_mismatch`**
  tensions (`hard` / `requirement_gap` / `governance` / `bounds_anomaly` / `semantic_advisory`) in
  tier 3", **with the direction LEFT OPEN**: the w1 data are noisy (96 vs 28, of which 86 are
  `scope_mismatch` and 94 of 96 sit on ONE `de` HTML page of race results), and the third reading (81)
  is a one-engine, old-build drain — confounded twice, not a noise estimate. **The incumbent's 1b
  tier 3 is the first clean replicate.** A `scope_mismatch` count is REPORTED as the scope machinery's
  throughput (each pair costs a rationale call — a cost item). `scope_mismatch` is minted for
  INCOMPARABLE scopes BEFORE any value comparison, so it records the machinery WORKING, not a
  contradiction. *Enforced by:* `census.py`'s tensions census BY TYPE, by producer and per document,
  with `km.tension_type` PARSED from `migrations/0001_initial_schema.sql` (`census.TENSION_TYPES`)
  rather than retyped, and per-document attribution via `pole_claims → km.claims.doc_id`.
* **Control leakage (decision 9) — report-only, per replicate, WITH the item ids.** Not a term in the
  §12 rating and it can never withhold. `[scope].control_leakage_ceiling` ships INERT at 1.0 **and is
  therefore NAMED in `[meta].deliberately_inert` at the pin, or `require_pinned` refuses the file**
  (§13 step 8); it and `control_leakage_exceeded: bool` are rendered as report flags. The gate form
  (majority-of-k with a ceiling derived from the incumbent's own 1b reading plus a binomial margin at
  n = 20) is NOT built this round. Why: n = 20 controls means ONE item = 0.05, the w1 candidate sat EXACTLY on the pinned
  0.25 ceiling, and `--rotate` mechanically raises an ANY-replicate OR-rule.
* **Paired OCR worse-fraction (decision 10) — report-only, per language and per tier, with its
  effective n and its tie count.** ε = 0.005 (`ocr_arm.PAIRED_EPSILON_CER`), ties excluded, non-figure
  layouts. **NO new `paired-worse-frac` bound kind is built and `bars.BOUND_KINDS` is untouched.** Why:
  on w1 EN reads 27 non-tied of 49 pairs at 0.481 — a coin flip — and roughly half of those are
  figure-layout pages whose silver excludes figure text; tie rates rise on a lighter pack (EN clean
  54 %, RU clean 80 %), so on the ruled gate pack the row is withheld by construction. A gated form is
  **infeasible for RU on this corpus** (≥ 150 RU clean pages needed at an 80 % tie rate against ≈ 56
  reachable). The hard-page (incumbent-failure-selected) stratum is REPORT-only in every form — it has
  no candidate-selected counterpart.
* **Near-blank pages (decision 11) — report-only, per tier per 100 pages, on BOTH arms**, printed
  beside the `silent_fabrication` candidate list, **with the `legible_pages_lost` list computed and
  printed** ("a page the candidate returns near-blank that the incumbent transcribed at CER < 0.05").
  **That list is a printed diagnostic, NOT a verdict term: it never withholds, never conditions and
  never produces NO-SWAP this round.** Why: the property is SIGN-AMBIGUOUS — abstaining on an illegible
  page is CORRECT, and the candidate's w1 escalations turned two quarantined pages into confidently
  wrong transcripts at CER 5.56 and 2.39. **PREREG-e6 §4 item 3's prose (`abs-max` = the incumbent's
  count) is the recorded defect.**
* **`silent_fabrication_pages` — a LIST for a human read, never a count** (`ocr_arm.silent_fabrication_candidates`,
  capped at 10 per arm, worst CER first): non-figure, output alnum ≥ 0.5 × silver alnum, CER > 1.0,
  `finish = stop`, no runaway flag. Rev 1's figure-inclusive definition read EN 4 vs 8 with 11 of the
  12 EN hits `figure_heavy` — i.e. it measured the silver's figure rule.
* **The escalation skip is NOT adopted.** 1b logs `first_finish_reason` / `first_stop_reason`; the skip
  is evaluated on RESCUE QUALITY, not time saved, in a later round. (w1: incumbent escalations rescued
  0/13 pages, the candidate's 5 of 16 — of which 2 are the fabrication class.)
* **The anchor is REPORTED, never rated**: `anchor_delta` with `tripped: bool`
  (`tripped = delta < [scope].anchor_delta_report_bound`). n = 10 passages, 1.5 items of F1 resolution,
  w1 delta −0.029. It NEVER changes the rating. **Its bound is still PINNED, at −0.15** (window 1's
  value): the shipped `−1.0` is in `bars.SHIPPED_INERT`, so leaving it there forces the key into
  `[meta].deliberately_inert` or the pin is refused — and a report flag that can never read `tripped`
  reports nothing. §13 step 8. **`[scope].control_leakage_ceiling` is the one that IS named in
  `deliberately_inert`**, with the reason in this section.

---

## 12. Verdict rules (prose statement of `bars-w1b-ingestion.toml [verdict]`)

Unchanged from window 1 (PREREG-e6 §6) except that **rule 3's scope rating is now the schema-2
conjunction**. Applied in exactly this order:

1. **Any WITHHELD reason ⇒ `VERDICT WITHHELD`**, reasons printed in place of the verdict. WITHHELD
   precedes every other term, including the rating. 1b's withheld reasons are window 1's, plus the
   three schema-2 additions: an arm with no `soak.json`; the throughput rows when the machine-read
   build strings differ between arms or either is absent; and the OCR rows when the arms' recorded pack
   shas differ from each other or from `[meta].ocr_pack_sha256`, or either is absent.
2. **Any tier-3 flag ⇒ `NO-SWAP`** (`tier3_flag_blocks_swap = true`), the OI-286 latch's
   `dispatch_alerts_coverage` included.
3. **Scope rating ≠ `HIGH` ⇒ `NO-SWAP`.** **Rule 3 v2, schema 2:**
   **`HIGH` iff ALL THREE hold — metric A's bound is met (BOTH sub-bounds), AND metric B's bound is
   met, AND the `realcorpus_floor` tier-2 row's status is `ok` OR `condition`. `NONE` otherwise.
   `MODERATE` is RETIRED** (the schema-1 reader keeps it so a w1 file still renders). Metric A's term
   is a CONJUNCTION, so the `terms` payload NAMES the failed sub-bound — `metric_a_per100` or
   `metric_a_family_layerskip` — never a bare "metric A not met". **Any UNMEASURED or voided term ⇒
   `NONE` AND a withheld reason**, so the cell renders WITHHELD and never a rating. The
   `realcorpus_floor` reading is `ok|condition` **because the identical row is also verdict rule 4**,
   where a within-tolerance breach is swap-eligible; two readings of one row would give one file two
   verdicts. A row that is `breach` fails rule 3 AND rule 4.
   **The silence mechanism, restated:** a pinned schema-2 file MUST carry a `realcorpus_floor` tier-2
   bound that is present, greater than −∞, and whose row the run MEASURES. It is not an anchor bound —
   an n = 10 directional tripwire cannot keep silence from scoring 1.0.
4. **Any tier-2 bound breached BEYOND its tolerance ⇒ `NO-SWAP`**, regardless of benefits.
5. **More than `swap_with_conditions_max_breached_tier2` (= 1) bounds breached within tolerance ⇒
   `NO-SWAP`.** The count is over ROWS, and each per-language OCR row is its own row. **In 1b the ONLY
   row that can read `condition` is `[tier2].realcorpus_floor`** (`bound −0.05`, **`tolerance 0.05`**):
   a benefit-signed delta in `(−0.10, −0.05]` is the one condition this bars file can produce, and it
   is simultaneously rule 3 v2's third term (read `ok|condition` in both places). **Every other 1b
   bound carries `tolerance = 0`**, so it reads `ok` or `breach` and never `condition` — including
   `ocr_clean_median_cer`, whose RU row therefore goes straight to `breach` ⇒ rule 4 ⇒ NO-SWAP on any
   excess at all (§1.5: it is the ALTERNATIVE encoding, `bound = 0, tolerance = 0.005`, that would
   make a slightly-worse language a condition — the same bar text, the opposite verdict). The EN OCR
   rows render `report` via `Bound.languages` and are never counted. **Rev 1 said the RU CER row was
   the only possible condition; that was wrong on the one bar it named.**
   *Enforced by:* `scorecard`'s status ladder — `ok` when `excess ≤ EPS`, `condition` when
   `excess ≤ tolerance + EPS`, `breach` otherwise.
6. **Exactly that many or fewer, and at least one ⇒ `SWAP-WITH-CONDITIONS`**, each condition named.
7. **Otherwise ⇒ `SWAP`.**
8. **`claim_plane_requires_task_leg = true`**: with no window-2 task leg, a `SWAP` or
   `SWAP-WITH-CONDITIONS` becomes **`SWAP-PENDING-W2`**. A `NO-SWAP` is unaffected.

**Refusals are NOT verdicts.** A moved bar, a moved overlay, a wrong `baseline_run` or a stamp
violation exits 4 and renders nothing. **Exactly on the bound passes it** (1e-12 epsilon).
**`SWAP` is a RECOMMENDATION to the owner and nothing else** — the validator never flips anything.
**A bar that turns out to be wrong is recorded as wrong against the reading it produced, and its defect
is filed. It is not edited.**

---

## 13. The pin-day checklist (adapted from PREREG-e6 §1.3)

Run in order. Nothing later is safe if something earlier was skipped. The freeze is anchored in **git**,
not in the run root.

0. **The revision closing every BEFORE-RUN item is COMMITTED before step 2.** **Rev 4
   (2026-09-06 04:35Z (commit `2a2e34bb`), session 72) is that revision**: it closes [OPEN-6] (pack sha
   `f9c1b60369c6df68c2023daa083acea81534e33380fc90e78fb04cc83e6fc406`, RU 35 / EN 85) on top of Rev 3's
   [OPEN-1], [OPEN-2], [OPEN-3], [OPEN-4], [OPEN-7], [OPEN-9], [OPEN-10] and [OPEN-13] (and the before-pin
   [OPEN-5], [OPEN-8]); records the harness commit carrying the round-4/5 folds AND the [OPEN-3] mechanism
   pieces (`29ec11bb`, §7.1, §9); and records the stability soak's verdict as **PASS** (§9 [OPEN-10]) — a
   Rev 4 recording anything else would have re-opened [OPEN-10], and step 2 would not run. This commit
   **must be an ancestor of `[meta].pinned_commit`**; check it at step 8
   (`git merge-base --is-ancestor <the Rev-4 commit> HEAD`).
   **Standing authorization (owner, ~03:00Z S72), recorded here as the ordering rule it is:** once the
   stability soak passes all thirteen refusals AND the Rev-4 commit lands, the official step-2 soak
   launches without further approval. **On PASS ⇒ the pass is recorded and the session closes; on
   blocked/failed ⇒ that is recorded and the session closes with the official soak still owed.**

1. **Run root** = `eval/reports/session-<N>/e6/`, INSIDE the repository. `arm-register` refuses a
   candidate whose run root is outside it (exit 4).
2. **Incumbent soak** — `python -m model_validator soak --run-root R --window w1b-ingestion --arm
   incumbent --minutes 120 --dispatch-url "$KM_DISPATCH_URL"` on the RESTORED PRODUCTION SET (no swap).
   Writes `soak.json` only.
3. **Incumbent tier 0** — including the MACHINE read of each served engine's `/version`
   (the function `tier0.engine_versions` writes `tier0.json`'s `versions` table — a row per alias
   `{build, build_raw, served_ids, served: bool}`; an alias the dispatcher reports down is a
   `served: false` row and is never probed; the top-level `versions_skipped` string is written ONLY
   when no extract engine is served at all). Gating reads `build`, never `build_raw`.
4. **`arm-register`** — the ONLY slot between tier 0 and the first leg (it requires `soak.json` and
   tier 0, and refuses once any `**/scored.json`, `**/raw.jsonl` or `tier2/*.json` / `tier3/*.json`
   exists). Attestation carries the **five required keys** `{vllm_build, served_name, quantization,
   max_model_len, max_tokens_cap}`, matched BY KEY NAME (a renamed `vllm_version` never satisfies it),
   with `max_model_len` cross-checked against tier 0's machine read and `served_name` cross-checked
   against the weights the dispatcher reports. `--soak-minutes 120`.
   **Three further doors the operator WILL meet here, omitted from Rev 1:**
   * **exit 7 — the soak's BINDING** (`arms._soak_binding_refusal`): `soak.json` must carry `window`
     and `arm` stamps equal to the arm being registered, and `engine_identity_after[alias].weights`
     equal to what the dispatcher serves NOW, for every served extract engine. **A `soak.json` copied
     from the sibling arm, or a soak run before a re-serve, is refused** — both 1b arms share one run
     root and the production aliases, and `soak` refuses to overwrite without `--force`, so a stale
     file in the arm dir is the DEFAULT state on disk when the candidate is served.
   * **exit 3 — `unserved_aliases`**: an alias the dispatcher's single `/status` snapshot marks
     `down` refuses registration **even though its start-up `engine_identity` fingerprint is still
     present** (the map is written at start-up and outlives the engine — the OI-289 crash class).
     Restart the engine, re-run tier 0 AND the soak, then register. A served extract engine reporting
     NO weights at all is likewise exit 3 (not measurable, so `served_name` can be checked against
     nothing).
   * **exit 7 — `vllm_build` vs tier 0**: the typed `vllm_build` must name a build tier 0 confirmed
     off the served engines' `/version`. §1.7's "a cross-check" is that door; the equality that
     GATES the throughput rows is still the machine read.
5. **Incumbent legs, in this order** — throughput (≈ 10 min, same build as everything below) → scope
   **Precondition for the OCR leg (Rev 4):** the Fable-silver transcription of the staged gate pack (two blind passes over `eval/silver/ocr-1b-lightmedium/staged/`, alignment, adjudication — the E5 leg-3 procedure) is COMPLETE and committed before the OCR leg runs; the soak (step 2), tier 0 (step 3), `arm-register` (step 4) and the throughput/scope/realcorpus legs do not wait on it.
   k = 3 `--rotate --seed 0` (≈ 20 min) → realcorpus, 197 chunks (≈ 20 min — the conjunction's only
   silence penaliser, so a 1b that omits it has no silence mechanism) → OCR on the 1b pack → tier 3
   with the typed tensions census (≈ 80 min, into the throwaway `km_e6`).
6. **`max(scored_utc)` across every incumbent file is checked to be strictly BEFORE the `pinned_utc`
   about to be written**, comparing TZ-AWARE timestamps.
7. **`python eval/tools/model_validator/ceiling_probe.py --run-root R --window w1b-ingestion --arm
   incumbent --all`** → `ceiling-probes.json`. Copy `{script, value, arm, utc}` per bar from that file —
   and, on `[scope].metric_a_bound` alone, **`derived_bound` as well** (§7.1: the pinned level IS that
   number); transcribe none of them by hand.
8. **Fill `[meta]` IN FULL and write the derived bounds**: `pinned = true`, `pinned_utc` (RFC-3339,
   UTC-aware), `pinned_commit` = the CURRENT `HEAD` (the PARENT of the commit about to be made),
   `pin_tag = "e6-pin-w1b-ingestion"`, `baseline_run` spelled in full, `overlay_sha256`,
   `baseline_scope_raw_sha256`, **`ocr_pack_sha256` (non-blank — `require_pinned` refuses a pin that
   carries an OCR bound and leaves it blank)**, and `deliberately_inert` naming every bar knowingly
   left at its shipped placeholder. Then the derived bounds: metric A's X level (= the copied
   `derived_bound`, §7.1), N, metric B's Wilson
   bound, the throughput ratio, and the two `[tier3.ceiling_probe.*]` sub-tables.
   *Also here:* the human step — for each gated bar, the §1 (a)–(d) answers written, not asserted
   (§1.3's (c) was a PENDING placeholder until this step filled it — FILLED S73, 11:54:33Z; §1.7's is ratified policy, §2).
   *Also here, two pin-day traps this checklist would otherwise create:*
   * **`deliberately_inert` is NOT expected to be empty.** `bars.SHIPPED_INERT` carries
     `scope.anchor_delta_report_bound = −1.0` and `scope.control_leakage_ceiling = 1.0`, and §11 keeps
     both report-only and shipped INERT. `require_pinned` refuses a pin that still holds a shipped
     inert value unless the key is NAMED. **Pre-registered here:** pin
     `anchor_delta_report_bound = −0.15` (window 1's `tripped` bound — the anchor is REPORTED, never
     rated, so this only sets when the report flag reads `tripped`), and name
     **`scope.control_leakage_ceiling`** in `[meta].deliberately_inert` with the §11 reason. Add
     `scope.metric_a_bound` there too if, and only if, the X = 0 edge case of §7.1 fires.
   * **The bars file's `[scope]` comment must be CORRECTED in the pin commit.**
     `bars-w1b-ingestion.toml`'s `[scope]` block still says "X and N are derived from the OI-144
     production ledger" — §7's central finding is that they **cannot be** (the ledger justifies the
     FORM and neither level). Since this file declares that the bars file GOVERNS on disagreement, a
     comment stating a derivation that does not exist is the governing document's defect. The w1b
     pair is not yet frozen, so the correction is free; after the tag it is not.
9. **`scope --rescore --arm incumbent`** under the pinned overlay (the ONE legitimate post-pin
   incumbent artefact), VERIFIED: its `overlay_sha256` equals the pin's and its `raw_sha256` equals
   `[meta].baseline_scope_raw_sha256`. This happens BEFORE the pin commit so the re-scored file is IN it.
10. **ONE commit** carrying `bars-w1b-ingestion.toml` + `aliases-overlay-w1b-ingestion.json` + the run's
    `arms.json` + the re-scored file, **annotated-tagged `e6-pin-w1b-ingestion`** (`git tag -a`; a
    lightweight tag is refused), **then PUSHED** (`git push origin e6-pin-w1b-ingestion`).
    `check_git_freeze` verifies the tag object against `origin` and REFUSES an unpushed or diverged
    tag — an unreachable `origin` is a refusal too, because "I could not check" is not "it holds".
11. **Swap to the candidate** — `km.toml [hosts.urls] km-ocr → :8001`, the LiteLLM alias, every engine
    answering `/v1/models`, production `km` job-idle (0 queued/running), then
    `sudo systemctl restart km-dispatch.service`. A swap under a RUNNING dispatcher returns
    `drift == "weights"` → affinity pin + `DISPATCH_ENGINE_MISMATCH`, which changes placement and
    therefore the measurement.
12. **Candidate soak (120 min) → tier 0 → `arm-register` → the same legs in the same order → swap back
    (revert, restart) → scorecard.**

**After the tag, the standing rules:** nothing in `bars-w1b-ingestion.toml` or its overlay moves —
neither committed nor dirty in the working tree; no `--resume`, no re-run, no re-registration of the
incumbent; `arms.json` is committed after EVERY candidate registration; never `--run-root` elsewhere and
never `--bars` / `--overlay` at a non-canonical path.

---

## 14. The baseline row (filled at the pin, from the run, not from memory)

| field | value |
|---|---|
| run root | `eval/reports/session-72/e6` (the arm was registered under session 72's root; the run executed in session 73) |
| `baseline_run` | `eval/reports/session-72/e6/w1b-ingestion/incumbent` |
| served weights (dispatcher `engine_identity`) | `Qwen/Qwen3.6-35B-A3B-FP8` on km-extract-1 and km-extract-2, `max_model_len` 65535 on both |
| machine-read build (`tier0.engine_versions`, per engine) | km-extract-1 `0.28.0` / km-extract-2 `0.28.0` (identity_confirmed on both); km-ocr `0.28.0` from the soak's identity read |
| placement | `free` |
| owner attestation (five keys) | `{"max_model_len": 65535, "max_tokens_cap": 30720, "quantization": "FP8", "served_name": "Qwen/Qwen3.6-35B-A3B-FP8", "vllm_build": "0.28.0"}` (registered 2026-09-06T09:44:11+00:00) |
| `soak.json` — `minutes_under_load` / `dispatch_engine_down_count` | 120.0 / 0 (started 2026-09-06T04:42:51+00:00, `exit_reason` completed, 2 engines, 16 + 8 wide, 2,906 ok / 0 errors) |
| `pinned_utc` / `pinned_commit` (the pin commit's PARENT) | `2026-09-06T11:54:33Z` / `187b2c86f8f46cff0cdfa4c7b1214578a749f7b3` |
| `pin_tag` (annotated, pushed) | `e6-pin-w1b-ingestion` |
| `overlay_sha256` | `ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356` (the EMPTY overlay, [OPEN-13] CLOSED S72 ruling 7) |
| `baseline_scope_raw_sha256` | `45b4747f6d24fe0b3eb1be2d72b6bcf71776b20d3734fefef7e3f76100c7950c` |
| `ocr_pack_sha256` (per pack, in pack order) | `["f9c1b60369c6df68c2023daa083acea81534e33380fc90e78fb04cc83e6fc406"]` — *written into this PREREG BEFORE the OCR leg (Rev 4, [OPEN-6] CLOSED) and echoed at the pin* |
| `deliberately_inert` | `["scope.control_leakage_ceiling"]` — X ≠ 0, so `scope.metric_a_bound` is NOT named; `scope.anchor_delta_report_bound` pinned at −0.15 |
| scope `--seed` / `--rotate` / combined `batch_plan_sha256` | 0 / true / `2fd4bcea70c85be6b2e009ec5279048e1fc55f7663034debcf69873096ed9837` |
| `metric_b.n.labels_anchored_ge1_replicate` and `n.replicate_slots_dropped` | 129 and 0 |

**The pinned levels (copied from `ceiling-probes.json` 11:38:25Z and `metric_b_wilson.py`, never typed):** X = `metric_a_bound`
**2.290928** (= 0.40 × the incumbent's 5.727319 unscoped collisions per 100 scope-item claims, n = 1,973; abs 113); N =
`metric_a_family_bound` **6** (`layerskip` family, incumbent 112 of its 113); B = `metric_b_bound` **0.76836**;
`realcorpus_floor` probe value 0.694444 (= 1.0 − 0.305556, chunk-bootstrap SD 0.027634, seed 20260905, B 2000);
`throughput_abs_floor` probe 148.313 tok/s (floor stays 46.5); `throughput_per_stream` probe 1.0 (convention; floor 0.5,
tolerance 0.0); `ocr_clean_median_cer` probe 0.007053 (RU, n 35 — the full gated population; EN scored n = **84 of the manifest's 85**: `03077465bf28-0104` has no silver, blocked by content filtering on both transcription passes twice, skipped-and-named by the leg on both arms); `ocr_empty_output_pages` probe 0 (n 119); tier-3
probes 0 / 0 (failed jobs n 4,465; advisory-rate delta on 18,270 claims). **Geometry note (pin review round 1, F5):** the incumbent's `layerskip` family holds 112 of its 113 unscoped collisions, so N = 6 (a ceiling the incumbent itself does not meet — a candidate-only replication tolerance, §7.2 by design) dominates X inside that family, and X binds only on out-of-family collisions; the two halves of metric A are therefore not redundant. **One departure from §13's letter, recorded:**
the incumbent's `scope/scored.json` was re-scored under the pinned overlay BEFORE the probes (10:40:25Z), not after
them, because the scope leg had been scored under window 1's overlay (OI-294, harness default not window-aware);
`raw_sha256` is unchanged and every gated reading is identical under both overlays, so step 9's verification holds
(`overlay_sha256` = the pin's, `raw_sha256` = `[meta].baseline_scope_raw_sha256`).

**Never compare against a historical number where a same-day one is available.** Historical figures on
a scorecard (session-9's gfail floor, session-61's RU CER 0.0173 / EN 0.0012, window 1's own readings)
are printed as CONTEXT with the reason they are not comparable.

---

## 15. OPEN items — what is owed, WHEN, and by WHOM

Numbered, one line each, in plain language. **The numbering is stable across revisions** — every
`[OPEN-N]` cross-reference elsewhere in this file resolves here — but Rev 2 splits the list by WHEN
the item must close, and corrects WHO owes it. **Rev 3 (2026-09-06) appends a CLOSED marker under
each item the session-72 owner rulings closed; no prior text is deleted, so the question each item
asked stays readable beside the answer.**

**Two kinds of row.** Most are **OWNER RULINGS OWED**. Four are **PROPOSED CONTROLLER
PRE-REGISTRATIONS**: plan §5 decision 3 RULES that X and N are "PRE-REGISTERED BY THE CONTROLLER"
("mine to derive and yours to see"), and plan §2.1 pre-registers metric B's margin as a one-sided
95 % binomial lower margin at the label n — so the interval FAMILY and the tolerance level are the
controller's derivation choices, not questions the owner must answer for the file to be complete.
They are written here as pre-registered VALUES **subject to the owner's veto**: if the owner is
silent, the stated value stands. Written the other way round, the controller would have no
pre-registered value at all if no ruling came back.

### 15.1 Owed BEFORE the incumbent's soak / first leg (closed in the Rev 4 commit — Rev 3 closed the other eight, Rev 4 closes [OPEN-6])

1. **[OPEN-1] X's form — OWNER RULING.** Do we pin X as a RULE — "the candidate must remove 40 % of
   whatever the incumbent's own 1b rate turns out to be", with the number computed on pin day — or as
   a FIXED number written today? The rule departs from the literal wording of decision 3.
   **CLOSED (S72 ruling 2, 2026-09-06): the RULE.** The departure from decision 3's literal wording is
   recorded with the ruling (§7.1); a fixed level is the alternative NOT taken.
2. **[OPEN-2] The 40 % — OWNER RULING.** Is 0.40 the factor? It is a policy choice with nothing
   measured behind it; 0.3 and 0.5 are equally available and equally pre-registrable.
   **CLOSED (S72 ruling 2, 2026-09-06): s = 0.40 is ratified**, as the bare policy choice it is.
3. **[OPEN-3] X's missing safeguard — OWNER RULING.** Under the rule, the automatic check on X cannot
   catch a mis-typed level (it compares the bound with the number the bound was computed from). Do we
   build the three small pieces that make it a real check (§7.1), or pin a fixed level instead?
   **CLOSED (S72 ruling 2, 2026-09-06): the three pieces are BUILT** — `[scope].metric_a_bound_rule`
   in the bars file, `derived_bound` emitted by `ceiling_probe metric-a`, and
   `scorecard._verify_ceiling_probes` refusing `metric_a_bound != s × value`. The landing commit is
   `29ec11bb` (merge of lane range `64527e93..185e5656` (13 lane commits on top of the S72 dispatch fix `64527e93`); Fable rounds 1–4, reports `eval/reports/session-72/e6/reviews/x-rule-mechanism-round{1,2,3,4}.md`) and this file is re-read
   against it in the Rev-4 commit (§7.1, §9).
4. **[OPEN-4] N — PROPOSED CONTROLLER PRE-REGISTRATION, owner's veto.** **N = 6** is pre-registered
   on §7.2's lattice tables (it fails NO candidate slot outright, where N = 3 fails the five slots of
   ≥ 25 claims). **N = 3 is equally pinnable on the same tables** if the defect is read as strictly
   deterministic, and lane E5 records no objection to it. If the owner says nothing, **6 stands**.
   ⚠ Whichever is pinned, **no committed mechanism can contradict it** (§1.2): N's only defence is
   this written pre-registration and the scorecard's rating term.
   **CLOSED (S72 ruling 3, 2026-09-06): N = 6 stands** — the owner did not veto. **N = 3 is recorded
   as the equally pinnable alternative**, not taken.
6. **[OPEN-6] The OCR pack's identity and per-language size — OWNER RULING** (both halves, and BOTH
   are before-run: `[meta].ocr_pack_sha256` is written into this file BEFORE the OCR leg runs). The
   pack is not built, so its sha list and its RU/EN page counts are blank. RU is capped at ≈ 56
   reachable light/medium pages, so the approved ≥ 120-page silver leg is mostly EN unless we generate
   more RU light/medium pages. Confirm the split, and confirm that the reported stratum reuses the
   existing EN 51 / RU 58 silver.
   **CLOSED (S72 ruling 9, 2026-09-06 ~03:20Z; Rev 4 04:35Z (commit `2a2e34bb`)): option A — fresh RU 35 / EN 85, pack sha
   `f9c1b60369c6df68c2023daa083acea81534e33380fc90e78fb04cc83e6fc406`, verified by Fable ×2 and merged (`eb3e3b50`); see §5.**
   *(Rev 3 read:)* **STILL OPEN at Rev 3 (2026-09-06) — the ONLY before-run item left.** The OI-288 blocker is ruled,
   and the pack is being built by the S72 pack lane (worktree `agent-aaf872e46d6a8ed80`, target path
   `eval/silver/ocr-1b-lightmedium/`); the sha list (`f9c1b60369c6df68c2023daa083acea81534e33380fc90e78fb04cc83e6fc406`)
   and the per-language n (35 / 85) are filled in the Rev-4 commit, before the incumbent's
   soak. **Until then this file is NOT RUNNABLE.** *(— superseded by the Rev 4 closure above.)*
7. **[OPEN-7] The 180° flip (OI-288) — OWNER RULING.** Option A (keep, label, fix the generator line,
   file regeneration against E-final — recommended), B (regenerate the 17 affected documents, which
   breaks 165 committed files' join keys), or C (an orientation pre-pass in km — out of scope).
   **The pack build is blocked on this, so [OPEN-6] cannot close before it.**
   **CLOSED (S72 ruling 1, 2026-09-06): option A** — keep + label the 42 pages, fix
   `render_scan_sim.py:851` `randomize=1 → 0`, persist the fallback record into the manifest, and add
   an `orientation` column to the 1b pack manifest; **regeneration (B) is filed against E-final**. The
   pack build is UNBLOCKED.
9. **[OPEN-9] The soak's thirteen refusals — OWNER RULING.** Nine of them are an amendment to the
   three the plan pinned. Ratify all thirteen as written, or name the ones you want narrowed. (If any
   is narrowed, the scorecard's withhold text is narrowed to match in the same commit.)
   **CLOSED (S72 ruling 4, 2026-09-06): all thirteen ratified AS WRITTEN**, none narrowed; the
   scorecard's withhold text stands unchanged. The ratified list is restated in §9.
10. **[OPEN-10] The serve itself — OWNER RULING.** Both extract engines must hold a 120-minute soak
    before the window opens, and as of 2026-09-05 km-extract-2 does not (OI-289 crash #4). Either the
    serving side is fixed, or you record a one-engine waiver here with its reason. **Until this
    closes there is no 1b window at all.**
    **CLOSED-ON-EVIDENCE (S72 ruling 8, 2026-09-06): option A. NO one-engine waiver.** The serve is
    described verbatim and PINNED in §9 (any change ⇒ redo soak + legs); the evidence is the
    120-minute stability soak at
    `/home/user/soak-bisect/20260906T0229Z-stability/e6/w1b-ingestion/stability/soak.json` (started
    02:29Z), **whose verdict Rev 4 records as PASS** (§9: completed, 120.0 min under load, 16 + 8 wide,
    two engines attested, 0 down, 0 errors over 2,903 requests, identity unchanged before/after) — so
    step 2 may run. The step-2 soak in the official run root remains the `arm-register` door.
13. **[OPEN-13] The overlay — OWNER RULING.** Round 1b gates no vocabulary-agreement bar, so the
    proposal is to pin the empty `aliases-overlay-w1b-ingestion.json` with no discovery pass. Confirm,
    or commission one (it must run before pin step 3, hence before the run).
    **CLOSED (S72 ruling 7, 2026-09-06): option A** — the empty overlay is pinned, **no discovery
    pass**, and the unmappable-key disposition is recorded NOT IN FORCE for gated bars (§0).

### 15.2 Owed BEFORE the pin only (may stay open while the incumbent runs)

5. **[OPEN-5] Throughput — OWNER RULING.** Ratify **parity (1.0) as the ceiling any speed-ratio bar
   may ask for** — a policy constant, since the incumbent's own logs cannot license asking a candidate
   to be faster — and pin the actual ratio floor (the bars file ships it inert). Nothing in the
   incumbent's legs depends on the answer.
   **CLOSED (S72 ruling 5, 2026-09-06, as AMENDED ~03:00Z, commit `018a4d75` — "stick with the plan"): option A** —
   **parity 1.0 is ratified as the ratio ceiling (a POLICY constant, recorded as such and not as a
   computed (c))** and `throughput_per_stream` is pinned at **bound 0.5, tolerance 0.0, GATED**.
   **§12 rule 5 is unchanged**: at tolerance 0 this row can never read `condition`, so
   `realcorpus_floor` stays the only condition-capable row — the tolerance-vs-rule-5 tension the draft
   recorded is RESOLVED by that amendment. The bars-file edit (bound 0.5, tolerance 0.0) is made by
   the controller in the **Rev-4 commit**, not at pin step 8, and not by this file.
8. **[OPEN-8] The flipped severe cell — PROPOSED CONTROLLER PRE-REGISTRATION, owner's veto.** In the
   REPORTED stratum, 13 of the 25 RU severe pages are misoriented. It is a **report-only** stratum, so
   its disposition is the controller's: the proposal is that the cell is **LABELLED AND WITHHELD** (a
   per-cell number out of it measures orientation as much as it measures the arm). The owner may
   direct that it print a number instead.
   **CLOSED (S72 ruling 6, 2026-09-06): LABELLED AND WITHHELD** — the owner agreed with the
   controller's proposal; no per-cell number is printed out of that cell on either arm.
11. **[OPEN-11] What the realcorpus floor's probe means — SETTLED as semantics (A); (B) is a RECORDED
    REJECTED ALTERNATIVE.** Plan §2.5/§2.7 already make the probe value the reachable extreme and the
    chunk bootstrap the SE "reported", so (A) — "how much better than the incumbent a candidate could
    possibly be" — is the plan's reading and is what ships. **(B)**, the unpaired noise band as the
    gated value, is recorded as the alternative NOT taken; it is a one-line change of `value` and
    cannot be quantified before the incumbent's own 1b realcorpus leg has run. Listed here only so a
    reader can see it was considered; **no ruling is owed.**
12. **[OPEN-12] Metric B's margin — PROPOSED CONTROLLER PRE-REGISTRATION, owner's veto.** The
    interval FAMILY is the controller's derivation choice under decision 3 / plan §2.1: **a one-sided
    95 % WILSON score lower bound** is pre-registered (Clopper–Pearson is ≈ 0.0025 wider at these n
    and is the recorded conservative alternative), at **1× the margin**. If the owner is silent,
    Wilson at 1× stands. The recorded alternative the owner may direct instead is **2× the Wilson
    margin** — a fail then needs ≈ 2 labels of real difference — with the loss of power recorded.
    ⚠ §1.3's caution stands whichever is chosen: on the w1 scale an arm of EQUAL quality fails this
    bar with probability 0.026.

### 15.3 A RECORD, not a ruling

* **[OPEN-14] Tensions direction (per decision 8).** The typed-tension demonstration's direction stays
  OPEN in this PREREG; the incumbent's 1b tier 3 is the first clean replicate. **No action is needed
  and nothing is owed** — it is recorded so nobody later reads the silence as a prediction. (Rev 1
  listed it among the rulings owed; it is not one.)


**Also on the record, not a ruling:** OI-290 — a read-only scorecard re-render (`--dry-run` or
`--out-dir`) is owed before 1b if reviewers are to re-render window 1 from a copied run root to prove a
harness change did not move its verdict. Today the only re-render path writes into the frozen w1 root.

---

**Written 2026-09-05, before any 1b arm was served; Rev 3 written 2026-09-06 (session 72) applying
the nine owner rulings — and Rev 4 is the RUNNABLE pre-registration: every before-run item is closed, see
the banner at the top and §13 step 0.** The rules above are mirrored as data in
`bars-w1b-ingestion.toml` and enforced by `eval/tools/model_validator/{bars,scorecard,ceiling_probe,soak,arms,scope_probe,scope_scorer,ocr_arm,census}.py`,
so the runner cannot print a verdict the reader did not agree to in advance.
