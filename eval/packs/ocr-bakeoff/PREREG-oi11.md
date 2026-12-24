# OI-11 / OI-45 — OCR bake-off on REAL scans: PRE-REGISTRATION

## Rev 3 (2026-09-19, session 97, controller — **PINNED at this commit, tag `oi11-pin-bakeoff`**)

> **Rev 3 is the PIN.** It closes `[OPEN-2]` (dots side), `[OPEN-7]` and `[OPEN-12]`, records owner decision **D1** (session 97:
> **(c)**), and states the GATED SET and every bound as NUMBERS derived by the committed step-2b instruments from executed,
> committed legs. It rewrites no Rev-2.x body text; every change is a clause BY CITATION on the section it settles. Plan:
> `docs/plans/wave-8/w8-4-session-97-step2b-plan.md` Rev 2.1 (Fable-reviewed twice); legs and derive outputs under
> `eval/reports/session-97/w8-4/step2b/{legs,derive,claim-arms}/`; the pin verifier `scripts/oi11/pin_verify.py` and its record
> `eval/packs/ocr-bakeoff/pin/verify.json` (nine artefacts, four scorer files, every replicate run root's attestations and
> `ended_utc`). From this commit no edit to this file or to any pinned pack.
>
> **Serve fact (D2, session 97):** the first candidate leg found the `km-ocr-dots` serve corrupting tokens text-only (an FP8
> KV-cache quantization the owner removed); every candidate reading below is from the corrected serve, attested before and
> after each leg (`eval/reports/session-97/w8-4/step2b/d2-dots-serve.md`, probe script beside it). The served weights are
> `dots-studio/dots.mocr` = dots.ocr-1.5 rebranded (2026-03); §1's "dots.ocr" names this lineage.
>
> ### THE GATED SET AT THE PIN (supersedes §5.7b's table by citation; D-O-6 + D1 (c))
>
> | bar | population | form | incumbent comparator (scored pre-pin, §8 clause) | bound | tolerance / cap | status |
> |---|---|---|---|---|---|---|
> | §5.1 RU clean-tier CER | P3 gated RU, 35 pages (synthetic light/medium) | ratio-max on the 35-page median | `m_inc` = **0.00883** (mean of replicates 0.00905 / 0.00862; the frozen 0.00705 is history) | **`ratio_max` = 1.4** (replicate ratio 1.050 < 1.4 ⇒ the convention binds); absolute equivalent 0.0035 at `m_inc` (0.0028 at the historical floor). **Operating-scale (d): the one known-different arm on record, the E6 round-1b 27B, read 0.00905 vs 0.00705 = 1.28× — INSIDE this bar; the bar separates at the disqualification scale (P2 severe, 142×) only** (`probes/construct_d.txt`) | cap 2.0 (not reached) | **GATED** |
> | §5.1 (D-O-6 (d), D1 (a)) RU light CER | P2 light, 17 pages (SIMULATED scans of real RU text — never "real") | ratio-max on the 17-page median | `m_inc` = **0.00618** (replicates 0.00618 / 0.00618, ratio 1.000) | **`ratio_max` = 1.4**; abs. equiv. 0.0025 at `m_inc`. No known-different arm on record for this population (no (d) at operating scale — gated by the same convention as the RU bar, per D1 (c)) | cap 2.0 | **GATED** |
> | §5.3 claim differential non-regression | P1 light tier, 18 pairs, `per_pair` recompute (18/18 `both_present`, 0 quarantined, 13 `not_capped` + 5 `scoped`) | abs-delta | `r_inc` = **0.09049** (replicates 0.09118 / 0.08981) | **bound = -0.010 (spread 0.00137 < 0.01 ⇒ the convention floor)**, tolerance 0.01 | cap `s_max` = 0.0226 (not reached); admissibility both ≥ 0.10: **NO** — both replicates read BELOW 0.10 on this serve and code (the frozen E-final 0.10334 was a different serve and database, reported beside, never an input) | **REPORT-ONLY at the pin by its own pre-registered admissibility rule** (`claim-arms/claim-bound.json` `report_only_reason = base_rate`); D-O-6 (b)'s addition therefore does NOT land — the floor was pre-registered before any number and is not re-litigated after them (E6 window-1 lesson); the bound and tolerance are still published for the step-3 readout |
> | §5.4 runaway classes | per substrate: RU 35 / EN 84 gated pages | count bound | `c_inc` = **0** every class, both substrates (replicates 0 / 0) | **`k` = 1** every class, both substrates | — | **GATED per class per substrate** |
> | §5.1 EN real-scan CER (D1 (d)) | P3 EN `real_clean`, 84 pages (REAL scanned paper) | abs-delta on the 84-page median | `m_inc` = **0.00139** (replicates identical) | `abs_max` = 0.0028 (spread 0 ⇒ convention; 3.0× at `m_inc`) | cap 0.01 | **REPORT-ONLY** — no known-worse on record (D1 (c)) |
> | §5.6, §5.8, §6, §5.2, §5.5, §5.9 | — | — | — | — | — | report-only by their own construct arguments |
>
> **Stated plainly: the gated set carries NO real-scan bar and NO claim bar.** Both D-O-6 additions do not land at this pin — (d) by owner decision D1 (c) (the real-scan population is READ, report-only, for want of a known-worse), (b) by the pre-registered admissibility floor (both incumbent replicates below 0.10). The ruling assumed the frozen E-final base rate (0.10334, a different serve and database) and is amended here by citation, not re-litigated.
>
> ### Clauses by citation
>
> - **§4 / §8 rows 2–4 (comparator, stamp, register).** The gated incumbent legs are the step-2b replicate pairs (E3: `legs/E3-*`, six legs, `summary.json`; E4: `claim-arms/rep1`, `rep2`, `arm-summary.json` ended 05:11:13Z / 07:30:11Z), each SCORED before `pinned_utc` — the stamp reads every root's `ended_utc` against the tag's FULL commit timestamp (`pin/verify.json`, `pin_verify.py --expect --tag-date <%cI of the tag commit>`; a bare date refuses). Their five-key attestations before and after (`attest/*.json`) ARE this instrument's arm register; §8 row 4's "`arm-register` the HYBRID arm" reads "record the hybrid arm's attestation before and after its legs, pinned beside the incumbent's". Step 3's incumbent legs over the FULL packs run for the report-only readings only and never replace these comparators.
> - **§5.4 (iii) + `[OPEN-12]` (CLOSED).** `k` is derived PER SUBSTRATE from the INCUMBENT's own replicate pair over the gated pages themselves (the two silver inventories overlap on the 125 scan-converted RU pages, so no clean non-figure synthetic-RU page lies outside both scored samples — plan §2.1), as `k = |c_rep1 − c_rep2| + 1`, floor 1, with `c_inc = ceil(mean)`: both a population change and a formula change from the Rev-2 wording, candidate-blind either way (no dots emission enters). The PREREG's original pilot form survives report-only as `k_pilot_en` on SET-K (`derive/E1-pilot.json`).
> - **§4 SERVE PRECONDITION for every CANDIDATE leg (D2; the attestation is BLIND to it).** The five-key attestation cannot see the defect D2 found — E1's pre-fix `km-ocr-dots` attestation is key-equal to every post-fix one (the removed FP8 KV cache is not a key). So every step-3 candidate leg (OCR legs and the `hybrid1` claim arm) is PRECEDED by `eval/reports/session-97/w8-4/step2b/d2-dots-serve-probe.sh` with its output committed in the leg's run root; a non-SANE reading VOIDS the leg (transport class, never a content class), and the leg is not re-run until the probe reads SANE ×3. (The candidate pilot E2 ran on the fixed serve: the probe read SANE ×3 at 01:52Z BEFORE E2 (`eval/reports/session-97/w8-4/step2b/d2-probe-reading-0152Z.txt`) and again at 02:58Z AFTER the owner's second stack restart, before rep1 (`d2-probe-reading-0258Z.txt`); the three-page hybrid rehearsal that preceded E2 is `legs/E0b-hybrid-rehearsal/`.)
> - **§5.4 the READER (plan §2.7).** The candidate's class count is what the PRODUCTION reader `_runaway_reason` returns on the page's final result; a truncated or non-array dots body is the counted CONTENT class `dots_layout_failed` (never a VOID); the dots call's raw finish/stop reasons are reported beside, never pooled; VOID is reserved for transport/admission/identity failures.
> - **§5.1 caps (plan §2.2).** A replicate ratio above 2.0 (ratio form) or a spread above 0.01 (abs-delta form) makes the bar report-only (`spread_cap`); `min(m1, m2) = 0` likewise (`min_zero`). Neither fired.
> - **§5.3 (plan §2.4).** Reading = the light-tier `recall_strict` recomputed from `per_pair` (pooled matched/denominator; pairs with an empty `quarantined_halves`, `db_state both_present`, `denominator > 0`, `scope_state ∈ {not_capped, scoped}` — the scorer's own headline rule); `spread = |r1 − r2|`, `bound = −max(0.01, spread)`, `tolerance = 0.01` fixed, `r_inc = mean`, `s_max = 0.25 · r_inc`; a replicate is VOID on any non-`both_present` light pair, `identity_moved`, or a transport census > 0 / incomplete (`transport-census.json`, from the arm's own gateway ledger).
> - **§5.6 / §5.8 / §6 dots-side (c), report-only** (`derive/E2-pilot.json`, 118 excluded pages at width 8): `pages_per_hour` 2,626 vs the incumbent's 3,504 on SET-K (`E1-pilot.json`); `picture_flagged` 37/118 (`by_set.set-f` 20/20); `table_elements` 13, `table_elements_spanning` 3 (T-a reachable); `runaway` 0 on every class; `errors_content` 0 (the `dots_layout_failed` carrier); `dots_raw_finish` `stop` ×118; near-blank 11 (the reader's alnum rule on dots markdown, reported not gated). ⚠ **The `Picture` re-route is INERT on the gated populations** (P2 0/58, P3 0/120 figure pages, `ceilings/figure_fraction.json`, §5.6 (c)): on them the hybrid is a pure-dots one-call arm. Beside `k`: the SET-K pilot form `k_pilot_en` read 2 on `repetition_detected` (E1's one runaway page) vs the pinned `k` = 1 from the gated pages' replicates — reported, never an input.
> - **`[OPEN-2]` (CLOSED, dots side):** the dots-side (c) rows above are the pilot's readings; every bar without a dots-side (c) stays report-only by §5's rule.
> - **STEP 3, as this pin binds it.** Candidate OCR legs: `python -m ocr_bakeoff.pilot --arm hybrid --allow-scored --pages <set>` over the three gated populations and P4, each set added as a row of `eval/packs/ocr-bakeoff/pilot/manifest.json` by `scripts/oi11/pilot_pages.py` BEFORE the leg (the sha rule), `--attest` and the D2 probe first; readings by `derive.py` with the SAME scorer, masks and language; the comparisons: RU `m_cand / m_inc ≤ 1.4`, P2 light `m_cand / m_inc ≤ 1.4`, runaway `c_cand − c_inc ≤ 1` per class per substrate (the §2.7 reader), EN `m_cand − m_inc` REPORTED against 0.0028, claim `r_cand` classified `inside_bound / within_tolerance / beyond_tolerance` against `r_inc` + bound (REPORTED, report-only). The candidate's claim leg: `bash scripts/ocr-bakeoff/run-arm.sh hybrid1` (the arm NAME sets `hybrid_enabled = true`; a fresh `km_ocr`; the production set stopped as at E4). Readout vocabulary: the neutral labels only, never PASS/FAIL; FLIP/NO-FLIP is the owner's ruling under §5.7 as amended. **Cleanup owed:** `km_ocr` (dropped when nothing reads it) and the per-arm stores `/srv/km/{derived,raw,intake}-ocr/<arm>` (≈4.8 GB by `du -sb`, 2026-09-19) are named here so they are not forgotten.
> - **§9b `[OPEN-7]` (CLOSED):** every pack sha re-verified at the pin (`pin/verify.json` is cut immediately before the pin commit, so its `recorded_head` is the commit BEFORE the tagged one — the tag is the pin; `--tag-date` takes the tag commit's `%cI`) by `pin_verify.py --expect` (P1 `7fa6d377…`/`eacfc3b0…`/`1dbfe93e…`, P2 `a2d6c65d…`, P3 `f9c1b603…`, P4a 14 pages, P4b seed 20260737 tier light, arm-B 462 rows, the pilot manifest) and the four scorer files' commits recorded.
> - **§3b P4b:** built by `scripts/oi11/build_p4b.sh` at the STEM-keyed seed 20260737 (tier light, dpi 245); the page PNG is byte-reproducible, the assembled PDF is not (Pillow stamps a date) — the PNGs are the substrate.

## Rev 2.3 (2026-09-18, session 94, controller — UNPINNED)

> **Rev 2.3 adds ONE report-only paragraph to §5.6 (the `km-ocr` two-client census, lane P finding C6), by owner
> ruling at the session-94 lane-P sitting (D-IMPL-297). No bar, no threshold, no gated-set change. Rev 2.2 follows.**

## Rev 2.2 (2026-09-17, session 93, controller — UNPINNED)

> **Rev 2.2 records the SIX OWNER RULINGS D-O-1…D-O-6 (session 93, `D-IMPL-295`), BY CITATION.** It
> rewrites no Rev-2.1 body text: every ruling is added as a `RULED session 93 (D-IMPL-295): …` clause on
> the §9 / §9b row it settles, plus one clause each on §4 (the soak), §5.3 (the bar's NAME), §5.5
> (report-only, route back named), §5.8 (P4's composition) and §5.7b (the gated set). **Two of the six
> OVERRODE the lane's recommendation and are recorded as owner decisions, never re-litigated: D-O-1 (NO
> new soak, against the lane's conditional trigger) and D-O-3 (the claim leg runs IN-WINDOW, against the
> lane's offline re-score).**
>
> - **D-O-1 (`[OPEN-3]`) = (1) NO NEW SOAK** for `km-ocr-dots`: the five-key attestation plus the
>   before/after identity reads stand alone. **The OI-289 per-serve soak precondition that rides OI-382's
>   serve step is WAIVED BY THIS RULING for this serve** (§4). ⚠ owner override.
> - **D-O-2 (`[OPEN-4]`) = (1) report-only**, no third control arm; **building that control arm is the
>   named route back to a gated reading** (§5.5).
> - **D-O-3 (`[OPEN-6]`) = (1) IN-WINDOW**: §5.3's claim leg runs at **W8-4 step 3** with the extract
>   engines served beside the OCR arms; **transport failures (timeouts/408s) are CENSUSED OUT of the
>   reading**; **no `PENDING-CLAIM-LEG` deferral is pre-registered**. It is a QUALITY measurement (claims
>   lost/gained) — contention moves only the failure rate and the report-only throughput readings.
>   ⚠ owner override.
> - **D-O-4 (`[OPEN-9]`) = (4)+(1), with (3) the pre-registered fallback**: P1's frozen
>   `c3_claim_differential` is the REFERENCE SHAPE (**T2 / DIFFERENTIAL**, directional-only label), widened
>   with the **E5 leg-2 extraction-silver intersection where the packs overlap**; the **paired-agreement
>   diagnostic** is the fallback. **The bar is RENAMED "claim differential non-regression" and is never
>   called "recall"** (§5.3).
> - **D-O-5 (`[OPEN-10]`) = (3) BOTH HALVES, NEVER POOLED**: the **14 real table pages** (reference: the
>   Fable-silver transcripts) **AND** a **scan-sim render of the byte-pinned T4 `c2-duty-matrix-en.pdf`**
>   (reference: `generator-manifest.json`'s DECLARED cell structure — **never the parsed GFM**), scored and
>   reported separately. The table question stays **report-only — a diagnostic**; **the span-preserving
>   writer is the OI-253 / W8-6 BUILD question** (§5.8, §10).
> - **D-O-6 (§5.7b) = (d)+(b)**: a **REAL-SCAN gated population is added at W8-4** (P2's light/clean tier
>   or a purpose-built pack) **AND** the **claim differential non-regression bar JOINS the gated set**, its
>   bound derived from the INCUMBENT's replicate spread at 2b (candidate-blind), computable in-window given
>   D-O-3 and D-O-4. The **synthetic RU clean-tier CER bar STAYS**. **So the gated set at the pin is
>   {RU clean-tier CER (synthetic light/medium) · claim differential non-regression · a REAL-SCAN
>   population added at W8-4}**; the runaway class still waits for 2b's `k` (`[OPEN-12]`), and every other
>   bar stays report-only by its own construct argument.
>
> **STATUS: Rev 2.2, NOT PINNED.** The pin is still **W8-4 step 2b** and still needs the dots-side **(c)**;
> until that commit carries the annotated tag `oi11-pin-bakeoff`, **no arm may be served, registered or
> scored against this file**. These rulings close OPEN rows; they do not pin anything.

## Rev 2.1 (2026-09-17, session 92, W8-3 lane O) — **UNPINNED**

> **Rev 2.1 folds the Fable WORK review** (`eval/reports/session-92/w8-3/reviews/lane-O-work-round1.md`,
> READY-WITH-FOLDS, 3 MAJOR / 10 MINOR / 9 NOTE). The three MAJORs: **§6b now quotes the COMMITTED
> `census/figure.json` cells** (Rev 2 quoted an earlier code state's sweep — a pre-registration must
> never quote numbers its own committed instrument does not produce, and a test now pins every one);
> **the `[OPEN-5]` population gains a FURNITURE filter** (recurring logos/footers were ~26 % of it) with
> both counts emitted and both arm-B bias directions stated; and **the one gated bar gains a
> pre-registered DERIVATION RULE for its bound** (from the INCUMBENT's replicate spread, never from the
> candidate), §5.7's Rev-1 FLIP clause is corrected by citation, and §5.7b's consequence is numbered
> **D-O-6** with a recommendation.

> **STATUS: Rev 2.1, NOT PINNED.** The pin is **W8-4 step 2b**, after a bounded dots pilot sweep over
> pages excluded from the scored arms computes the dots-side **(c)**. Until that commit carries the
> annotated tag `oi11-pin-bakeoff`, **no arm may be served, registered or scored against this file**.
>
> **What Rev 2 changed** (W8-3 lane O; plan `docs/plans/wave-8/w8-3/lane-O-plan.md`, Fable round-1
> review folded): the **incumbent-side (c)** of every bar is now COMPUTED, by the committed script
> `scripts/oi11/incumbent_ceilings.py` from sha-pinned frozen logs, with its output committed under
> `eval/packs/ocr-bakeoff/ceilings/` — `[OPEN-2]`'s incumbent half is closed. §2a states the
> page-level ROUTING RULE up front; §5.8 adds the TABLE hypothesis and §5.9 the OCR-recall-on-hard-
> pages block (OI-257 + OI-258); §5.5 carries OI-256's multi-column census; §3 adds the **P4 table
> pack** and re-verifies every pack sha; §4 corrects the `km-ocr-dots` name/route facts and carries
> OI-382's acceptance check; §7 takes OI-319 **route (a)**.
>
> **What Rev 2 did NOT change:** every Rev-1 bar FORM, the two-question split (§1), the standing
> rules (§2), the packs already pinned (§3), and the rule that **a bar without its own (c) is
> report-only at the pin**. Corrections to Rev 1 are made **by citation** (`⚠ CORRECTED Rev 2`),
> never by deleting Rev-1 text.
>
> **This document does not authorise a run.** It is the artefact the owner's next INGESTION
> window is scheduled against.

### Rev 1 **DRAFT** (2026-09-11, session 81) — superseded by Rev 2, kept verbatim below

> **STATUS: DRAFT. Not a pre-registration yet.** Every number below is a **FORM** with the
> construct argument that must stand behind it, not a value. No arm may be served, registered or
> scored against this file until (1) the OPEN items of §9 are closed, (2) it has had its
> **D-IMPL-183 pre-execution review**, and (3) it is **PINNED** in a commit carrying the annotated
> tag `oi11-pin-bakeoff` — the same freeze shape E6 uses (`PREREG-e6.md` §1.3), for the same
> reason: a bar chosen after the numbers are known is not a bar.

**Owner ruling (D6), session 81, 2026-09-11.** OI-11's bake-off half and OI-45's in-page
localisation residual are **RE-OPENED AS ONE ITEM** for the next ingestion window, and
**serving `km-ocr-dots` is the owner's FIRST ACT there** — not a trigger that can postpone the
item (D-IMPL-267's correction to the deferred rows; `deferred-items.md:97,102`).

---

## 1. The two questions, deliberately separate

| # | question | what a verdict licenses |
|---|---|---|
| **A — the bake-off** | On REAL scans, does the **dots→Qwen hybrid** (`ocr.hybrid_enabled = true`, `km-ocr-dots` primary, `Picture`-flagged pages routed to `km-ocr`) beat **Qwen3-VL alone** (the incumbent `km-ocr`, D-IMPL-18) on transcription quality, on what the extractor can recover from it, and on throughput — with no regression on the runaway classes? | Only a `km.toml [ocr].hybrid_enabled` flip. Nothing else. |
| **B — in-page localisation (OI-45 residual 1)** | Does dots emit **usable layout boxes for figures INSIDE text pages** — i.e. can a `Picture` box be turned into a cropped figure export on a page whose other text is fine? | Only a decision to BUILD in-page figure localisation. It does **not** ride on A's verdict, and A's verdict does **not** ride on it. |

**They are scored separately and may disagree.** D-IMPL-18 already established the shape that
makes this necessary: dots' `Picture` flag was a *perfect page classifier* (100 % of figure pages,
0 % others) while dots' *transcription* of in-figure text was the worst arm in the bake-off. A
"dots is worse" verdict on A is therefore not evidence against B, and a "dots localises well"
verdict on B is not a reason to flip `hybrid_enabled`. **Reporting them as one score would let
each half be discharged by the other's measurement.**

**The prior being re-tested (and why it must be).** D-IMPL-18's numbers are from the **Wave-2
67-page SYNTHETIC render gold**, on the Sparks, in July: hybrid suite CER **0.0123 at 143 pg/hr**
vs Qwen-only **0.0182 at 101 pg/hr**. Every term of that is stale — synthetic renders, a different
machine, a different serving stack, and an OCR stage that did not exist. R3 and the master plan
both say it is **provisional on synthetic renders and re-confirmed on real scans**; this is that
re-confirmation, and it may reverse.

---

## 2. Standing rules that bind every arm (carried from `PREREG-e6.md` §0)

They are carried verbatim in force, not re-derived. The ones that bite hardest here:

| rule | how it is enforced |
|---|---|
| LiteLLM stable names only; never vLLM directly (NFR-1) | every call goes through `km.common.llm.LLMClient`. ⚠ **`km-ocr-dots` is a TENTH name** (CLAUDE.md:115 says nine) — **⚠ CORRECTED Rev 2 → §4b: it is the ELEVENTH gateway ROUTE and would be the ELEVENTH stable NAME; CLAUDE.md says TEN** and needs a **dispatcher engine row** as well as a gateway route — see §4 and §9 `[OPEN-0]`/`[OPEN-1]` |
| Probe by FAMILY before planning against an alias | `probe_chat_family` on `km-ocr` / `km-ocr-dots` (both are chat/vision routes, not `/embeddings`) |
| Cache-bust every gateway measurement (OI-57) | `extra_body={"cache": {"no-cache": true}}` on every call; `cache_posture` recorded per route |
| Dispatcher admission exactly as the pipeline does it (D-IMPL-217) | the arm self-admits via `/acquire`; a leg REFUSES to run without `KM_DISPATCH_URL` |
| The PRODUCTION OCR path, never a reimplementation | the arm calls `km.ingest.ocr.transcribe_page` (which is where `hybrid_enabled` actually branches, `ocr.py:440-467`), not a private copy of the hybrid rule. A bake-off of a reimplementation measures the reimplementation |
| Every number carries its trust label | `Fable-silver (machine, OCR)` for the silver packs; **`T2 / DIFFERENTIAL (bounded), directional only`** for every ocr-differential number (the registry's own words, `manifest.json`) |
| Empty denominators are `None`, never `0.0` | a rate over nothing is not a rate, and 0.0 reads as perfection |
| Byte parity is an INVALID gate (OI-69) | nothing hard-stops on a byte diff between arms |
| Checkpointing | `raw.jsonl` flushed per page BEFORE scoring; `--resume` re-runs only missing/errored pages; `units_recorded` / `units_failed` in every scored file |
| **Partial legs VOID** | `pages_scored < pages_requested`, a non-empty `errors`, an absent `units_failed`, a mid-leg identity change — the reading is WITHHELD, never rendered as a bad score |
| Lane dry-run timings are NON-EVIDENTIAL | throughput is read only from the controller's serial re-run |

**Pre-registered call shape.** Exactly `km.toml [ocr]`'s deployed values at the pin
(`max_tokens`, `temperature`, `repetition_detection`, `llm_read_timeout_s`), recorded into every
`request_shape`. The ONLY configuration that differs between the arms is
`[ocr].hybrid_enabled` (and, for arm C of §5, the prompt). **If any other key differs, the pair is
not a comparison.**

---

## 2a. The page-level ROUTING RULE, stated before any bar (Rev 2)

**What routes to dots, what to Qwen3-VL, what to both** — read out of the production path,
`src/km/ingest/ocr.py:440-467`, which is the path the arms call (§2's rule: never a reimplementation).
With `[ocr].hybrid_enabled = true`:

| page | dots (`km-ocr-dots`) | Qwen3-VL (`km-ocr`) | model calls |
|---|---|---|---|
| **every page** | **YES — always first**, with `DOTS_LAYOUT_PROMPT`, for the layout JSON | — | 1 |
| a page whose layout JSON carries **any** element of category `Picture` | yes (already spent) | **YES — the WHOLE page is re-transcribed** | **2** |
| every other page | yes | no | 1 |

⚠ **This rule is a DEFINITION of the hybrid arm, not a criterion.** What is pre-registered is
`ocr.py:440-467` **byte-for-byte as deployed at the pin**: the routing rule is part of the object
under test, and the bake-off does not measure it. Wave plan §4 W8-4 step 3's "if proven, **the
routing rule is built**, deployed and re-verified" names a **DIFFERENT object** — a NEW routing rule
(e.g. lane P's OCR-page-routing candidate under OI-393) is a behavioural delta that this run's
reading does **not** licence; it needs its own D-IMPL-191 demonstration (§10).

Five consequences that bind the readings below:

1. **dots sees 100 % of pages; Qwen sees only `Picture` pages.** "Both" is exactly the
   figure-carrying set, which is why the pack's figure fraction (`[OPEN-8]`) is §5.6's mix term and
   not a footnote.
2. The re-route is **page-scoped and all-or-nothing** — no sub-page composition exists. On a figure
   page the hybrid's transcription **is** the incumbent's, so a hybrid win there can only come from
   discarding the layout pass.
3. A `Picture` category also discards the dots markdown for that page, so **the reading-order pass
   never runs on a figure page** — a second reason §5.5's population is the non-figure multi-column
   set.
4. On a pack whose figure fraction is **0** the hybrid is a **pure dots arm**, one call per page.
   **Measured, Rev 2: P2 is 0/58 and P3 is 0/120** (§5.6 (c)). Those two packs therefore exercise
   *no re-route at all*, and a number read on them is a dots-vs-Qwen single-call comparison, never
   the production mix.
5. `_is_hybrid_config_error` classifies only an `httpx.HTTPStatusError`; a dispatcher refusal is
   `EngineNotServed`, which it never sees — hence §4's `[OPEN-0]` and the acceptance check.

⚠ **`ocr_conf` is not comparable across the arms**: on a non-figure page the hybrid returns
`conf = dots.conf` (`ocr.py:467`) — a different model's confidence. No bar reads it.

---

## 3. The packs — FROZEN before the run

Three packs, each answering a different objection. All three are already in the repo and are
**frozen by sha at the pin**; no pack may be built, extended or re-sampled after an arm has been
served.

| pack | what it is | n | pin (candidate values, re-verified at the pin) |
|---|---|---|---|
| **P1 — differential** | `eval/real/gold/ocr-differential/` — 69 scorable pairs of (born-digital original, `render_scan_sim` degraded render of that same file), 910 scorable reference pages. Truth is "the born-digital run" | 69 pairs / 910 pages | `manifest.json` `content_hash` **`7fa6d377…5bd0b7f`**; `pairs.json` sha256 **`1dbfe93e…45413875`**; `manifest.json` sha256 **`eacfc3b0…9dd2be31b`** |
| **P2 — RU real/simulated scans (session 61, OI-191)** | `eval/silver/ocr-fable-ru/` — the Fable-silver RU OCR pack, tiered light/medium/heavy/severe | 59 manifest rows / 58 pages scored / 55 in the means | `sample-manifest.jsonl` sha256 **`a2d6c65d…5e9cd13`** |
| **P3 — the light/medium GATE population** | `eval/silver/ocr-1b-lightmedium/` — the E6 round-1b pack, already a pre-registered object, 120 pages (35 RU synthetic light/medium gated + 85 EN `real_clean` report-only), 119 with silver | 120 pages | `[meta].ocr_pack_sha256` **`f9c1b603…3e6fc406`** (unchanged from round 1b) |

**Why three, and what each one cannot say.**

* **P1 is the only REAL-scan-shaped pack with a page-exact reference**, and it is `T2 /
  DIFFERENTIAL`: it measures the delta the OCR path introduces and **cannot say the digital run
  was right**. Every P1 number is directional. It is here because it is the only instrument that
  covers the multi-column running-header geometry OI-11 is actually about (the census: 20/418
  pages, 4/27 documents by the S75 re-derivation — the MAGNITUDE of the original "90/441" finding
  is **not** confirmed, its DIRECTION is; `open-items.md#oi-11`).
* **P2 carries the RU stratum**, which is **mandatory** by the baseline §5.1 rule that eliminated
  MinerU. It is 45 % forced-incumbent-failure pages by its session-61 design — **OI-288's lesson:
  headline all-pages CER and runaway counts on P2 are NOT gateable**, only the clean/light tiers
  are. This is pre-registered here so it cannot be re-learned at the readout.
* **P3 is the clean-tier gate population** with a pinned sha and existing silver, so the
  bake-off's clean-tier CER bar is read on the same object round 1b used — which makes the
  incumbent arm's number comparable to a reading that already exists.

### 3b. Rev 2 — the FOURTH pack, the sha verification, and a substrate finding

**P4 — the TABLE pack** (W8-4 step 3 runs the arms "over P1/P2/P3 **+ the table pack**). Two halves,
scored separately and **never pooled**:

| half | what it is | n | trust |
|---|---|---|---|
| **P4a — real** | the pages of P2 + P3 whose pack `layout_class` is `table` | **14** (P2 7, P3 7; by language: P2 und 5 / ru 2, P3 ru 4 / en 3) | `Fable-silver (machine, OCR)` |
| **P4b — synthetic** | a `render_scan_sim` degraded render of `eval/synthetic-t4/corpus/c2-duty-matrix-en.pdf` — the byte-pinned T4 document the **0/24 merged-cell** baseline was measured on (`generator-manifest.json`) | the document's pages | **`synthetic`** (D-IMPL-228/229) |

P4b's **reference is the cell structure declared in `eval/synthetic-t4/generator-manifest.json`**
(truth by construction), **never** the born-digital parse's GFM — that GFM is produced by the very
`rows_to_gfm` collapse the 0/24 finding is about, so scoring against it would measure against the
defect. P4b is built and frozen by sha before the pin; if it is not built, §5.8 reads on P4a alone
and says so.

⚠ **SUBSTRATE FINDING, measured in W8-3 and it constrains three sections.** The Fable OCR silver of
P2 and P3 is **line-free and table-free flat text**: **0 of 58** (P2) and **0 of 119** (P3)
transcripts contain a newline or a pipe character
(`eval/packs/ocr-bakeoff/census/{table,dense-list}.json`). The reference therefore cannot express a
table, a line or a block order at all, so **§5.8 (tables), §5.9(ii) (line-level recall) and §5.5
(reading order) are REFERENCE-BLOCKED on these packs** — a property of the reference, not of the
incumbent's transcription. CER and WER are unaffected: the scorer collapses whitespace runs before
scoring (`km.evalx.scoring.ocr._norm_ws`).

**Pack shas re-verified 2026-09-17 at `main` `f5ae1c07`** (lane O): all five values quoted in §3
MATCH today — `content_hash` `7fa6d377…5bd0b7f`, `pairs.json` `1dbfe93e…45413875`, `manifest.json`
`eacfc3b0…9dd2be31b`, `sample-manifest.jsonl` `a2d6c65d…5e9cd13`, `ocr_pack_sha256`
`f9c1b603…3e6fc406`. ⚠ **`[OPEN-7]` said "all four pack shas"; §3 quotes FIVE across three packs, and
Rev 2 adds P4** — the count is replaced by **one row per pinned artefact**, and the verification is
re-done **at the pin** (a sha copied from Rev 2 is no more the pin than one copied from Rev 1).

**Frozen also:** the silver transcripts themselves, the alignment masks, the language map, and the
scorer commit. **The dispute rule applies: a scoring disagreement at run time resolves by
EXCLUSION, never by relabelling** (D-IMPL-226 / Fable F11). No label file may be edited after a
measurement exists.

---

## 4. The arms and the serve identity attestation

| arm | `[ocr].hybrid_enabled` | aliases that must answer | note |
|---|---|---|---|
| **INCUMBENT** | `false` | `km-ocr` | today's production path (Qwen3-VL-8B-Instruct) |
| **HYBRID** | `true` | `km-ocr` **and** `km-ocr-dots` | `ocr.py:440-467`: dots layout first, any `Picture` category on the page ⇒ the whole page re-routed to `km-ocr` |

**The owner's serve act is step 0** and the item's first step (D-IMPL-267): `km-ocr-dots` served,
routed at the gateway, and added to the key's `allowed_models` — without the last of those,
`_is_hybrid_config_error` turns every page into `OCRHybridConfigError` and the arm is a
transport failure, not a reading.

> ⚠⚠ **Serving the alias at the gateway is NOT sufficient. The DISPATCHER refuses it first.**
> `km-dispatch`'s engine table is built ONLY from `km.toml [dispatch.engines]` (`km.toml:1836-1846`),
> which has no `km-ocr-dots` row. So on a serve-and-route-only setup the first page runs
> `ctx.llm.ocr_page(model="km-ocr-dots")` → the client self-admits via `/acquire` →
> `src/km/dispatch/server.py:458-461` returns **409 "engine not served"** →
> `src/km/dispatch/client.py:240` raises **`EngineNotServed`** (the class is declared at `:63`),
> which is *not* an
> `httpx.HTTPStatusError`, so `ocr.py:445-455`'s `_is_hybrid_config_error` never fires and the arm
> dies as an **unclassified transport failure on page 1**. (The alias hook itself exists:
> `llm.py` documents `km-ocr-dots` as deliberately outside `MODEL_NAMES`. The dispatcher table is
> the gap.)
>
> The missing acts are **`[OPEN-0]`** and they are the **OWNER's**, not a controller records edit:
> (i) a `[dispatch.engines]."km-ocr-dots" = { capability = "ocr", … }` row; (ii) its **GPU
> placement and the per-GPU ceiling consequence** — gpu-b already carries `km-extract-2` and
> `km-ocr`, and "ceilings are per GPU / per engine" (CLAUDE.md), so a third engine there is a
> budget decision, not a config line; (iii) a `km-dispatch` restart with `km` **job-idle** (a swap
> under a running dispatcher returns `drift == "weights"` ⇒ affinity pin +
> `DISPATCH_ENGINE_MISMATCH`, which changes placement between arms and therefore changes the
> measurement). The E6 five-key attestation and the dispatcher fingerprint apply to the new engine
> like any other.
>
> **§8 step 1 ASSERTS this** — it does not print it (OI-372): the dispatcher's engine list must
> contain `km-ocr-dots`, and the step exits non-zero if it does not.

**Five-key serve attestation, per alias, carried from E6 round 1b** (`arm-register`'s
`{vllm_build, served_name, quantization, max_model_len, max_tokens_cap}`, D-IMPL-248): recorded at
registration, re-read BEFORE and AFTER every leg. **A leg across which any key moved is VOID**, not
slow and not worse. **No new soak is required** (E-final's precedent, D-IMPL-273): the five-key
attestation plus the before/after identity reads replace it, because this bake-off's legs are
minutes-scale page sweeps rather than a 120-minute serving-stability question. `[OPEN-3]` records
the one case where that is wrong.

> **RULED session 93 (D-IMPL-295, D-O-1 — ⚠ an owner OVERRIDE of the lane's conditional-trigger
> recommendation): (1) NO NEW SOAK.** No soak of any length is required for the bake-off's `km-ocr-dots`
> serve — the five-key attestation plus the before/after identity reads are the whole precondition, and
> `[OPEN-3]`'s "if the legs run longer than ~30 minutes / if this is a first-ever serve" trigger does NOT
> fire this instrument. **The OI-289 per-serve soak precondition that rides OI-382's serve step is WAIVED
> BY THIS RULING for this serve** (and for this serve only — D-IMPL-248's arm order, the E6 windows and
> OI-289 itself are untouched).

**The incumbent's numbers are scored BEFORE `pinned_utc`**, the candidate's after its
`arm-register` — the E6 stamp rule, unchanged. A file scored on the wrong side of its stamp is
exit 4.

### 4b. Rev 2 — the name and route facts, CORRECTED, and OI-382's acceptance check

⚠ **CORRECTED Rev 2 (both halves of `[OPEN-1]` were stale).**
`km-ocr-dots` is **NOT** "a TENTH stable name where CLAUDE.md says nine":

* CLAUDE.md now reads **"Model access ONLY via the ten LiteLLM stable names"** (`CLAUDE.md:150`) —
  the tenth is **`km-adjudication`** (D-IMPL-289, session 91);
* the gateway **already routes `km-ocr-dots`**: `/model/info` lists **ELEVEN** routes, the ten stable
  names **plus `km-ocr-dots` → gpu-host:8007** (`eval/reports/session-92/close-facts.md:13-14`).

So: **`km-ocr-dots` is already the ELEVENTH gateway ROUTE, and would become the ELEVENTH stable
NAME.** What is still missing is the **dispatcher engine row**, and that is what makes the arm die on
page 1 (§4's box above).

**Independent evidence the alias has never been served on this host** (which is what makes the
five-key attestation and `[OPEN-3]`'s soak question real rather than rhetorical): `km-ocr-dots`
appears **nowhere** in the host's gateway ledger — `/srv/km/derived/gateway-ledger/`, 546 MB across
40 day-directories `2026-08-09`…`2026-09-17`, zero matching rows.

**Verified ABSENT at `main` `f5ae1c07`:** `km.toml` carries `km-ocr-dots` only at `[ocr]
hybrid_dots_model` (`:405-406`, with `hybrid_enabled = false`); there is **no**
`[dispatch.engines]."km-ocr-dots"` row (`:1966`…), and no `[hosts.map]` / `[hosts.urls]` /
`[hosts.ceilings]` entry. `src/km/common/llm.py:1419` still states the alias is deliberately outside
`MODEL_NAMES`. `src/km/evalx/adapters.py:525` still defaults the dots adapter to
`http://gpu-node-4:8006/v1` — a retired Spark host.

**OI-382's ACCEPTANCE CHECK for the W8-4 step-1 serve.** §8 step 1 **ASSERTS** each of these and
**exits non-zero** on any (OI-372: an act that mutates state asserts its post-state, never prints it).
Written here, executed at W8-4 — lane O executed none of them.

| # | assertion | why it exists |
|---|---|---|
| **A1** | the gateway's `/model/info` lists `km-ocr-dots` and it resolves to the expected upstream | it already does; the check pins it so a silent route removal is caught |
| **A2** | `km-ocr` **and** `km-ocr-dots` each answer a **FAMILY-correct** chat/vision probe, **cache-busted** (`extra_body={"cache":{"no-cache":true}}`) | probe-by-family; OI-57 |
| **A3** | `km.toml` carries `[dispatch.engines]."km-ocr-dots" = { capability = "ocr", cap = N, … }` **and** the `[hosts.map]` / `[hosts.urls]` / `[hosts.ceilings]` rows | **ABSENT today** — without it `/acquire` returns 409 → `EngineNotServed`, which `_is_hybrid_config_error` never classifies, so the arm dies as an unclassified transport failure on page 1 |
| **A4** | `km-dispatch`'s `GET /status` engine list **contains** `km-ocr-dots` with a non-zero cap, read **after** a restart taken with `km` **job-idle** | a swap under a running dispatcher returns `drift == "weights"` ⇒ affinity pin + `DISPATCH_ENGINE_MISMATCH`, which changes placement between arms and therefore changes the measurement. ⚠ The check reads the dispatcher's ACTUAL per-engine semantics for a one-engine capability; "free placement" is the EXTRACT PAIR's contract and is not borrowed here |
| **A5** | the alias is in the gateway key's `allowed_models` | without it every page is `OCRHybridConfigError` |
| **A6** | the **GPU-placement consequence is recorded**: gpu-b already carries `km-extract-2` + `km-ocr`, and ceilings are **per GPU / per engine**, so a third engine there is a budget decision, not a config line | CLAUDE.md; `[OPEN-0]` |
| **A7** | the **five-key attestation** `{vllm_build, served_name, quantization, max_model_len, max_tokens_cap}` is recorded for **both** OCR aliases and re-read before and after every leg (a leg across which any key moved is **VOID**) | D-IMPL-248, carried by §4 |
| **A8** | the records land **in the serving session**: CLAUDE.md's model-access paragraph (ten → eleven names), a `docs/model-mapping.md` row for the alias, and `src/km/evalx/adapters.py:525`'s stale `gpu-node-4:8006` default | OI-382's own requirement — otherwise the next reader is right to treat a `km-ocr-dots` call as a violation |

---

## 5. Bars (arm A — the bake-off). FORMS ONLY; each with its construct argument (a)–(d)

The **construct-validity rule (owner, session 70)** binds every one of these: (a) what property of
the MEASURED THING moves it; (b) what else moves it; (c) its ceiling/floor under the arms' REAL
emissions, computed from frozen logs by a committed script — **never assumed**; (d) evidence it
separates a known-better from a known-worse case. **A bar whose (c) is not computed before the pin
is report-only.** E6 window 1 is the lesson: `emission_recall_floor_high = 0.20` was unreachable by
construction (OI-287).

> **Rev 2: the INCUMBENT side of every (c) below is COMPUTED**, by the committed, sha-pinned,
> offline script `scripts/oi11/incumbent_ceilings.py`, output committed under
> `eval/packs/ocr-bakeoff/ceilings/` (`cer.json`, `wer.json`, `runaway.json`,
> `figure_fraction.json`, `throughput.json`, `claim_differential.json`, `paired_instrument.json`,
> `sources.json`, `ceilings.md`). The script emits **numbers and provenance only — no PASS, no FAIL,
> no bound** (a test asserts it). Each `⚠ OWED` below is answered in place with `✔ Rev 2` and the key
> path of the cell that answers it. **Three (c)s do NOT land, and each says why** (§5.3, §5.5, §5.6);
> those bars are **report-only at the pin** under this section's own rule.

### 5.1 `clean_tier_median_cer` — GATED (RU) once (c) lands, report-only (EN)

* **form:** `ratio-max` on the candidate/incumbent median CER over P3's **light/medium** tier,
  per language, `by_language[L]` — never pooled. The round-1b encoding and the quantile
  convention (`PREREG-e6-1b.md` §4) are carried verbatim.
* **(a)** transcription fidelity of the arm on a page the renderer did not destroy.
  ⚠ **Rev 2: the gated RU cell is measured on SYNTHETIC degradation** — P3's RU half is "35 RU
  synthetic light/medium gated" (§3), on a bake-off titled "on REAL scans" (§1). The simulator's own
  parameters therefore join (b). The reading carries that label everywhere it is quoted.
* **(b)** the alignment mask, the silver transcript's own errors, the language map, tier
  assignment, and the normalisation pass (`normalize_ocr_markdown`) — which must be applied
  **symmetrically to both arms** or the comparison is the normaliser's (the D-IMPL-18 defect that
  was caught pre-run, twice).
* **(c)** ✔ **Rev 2 — LANDED** (`ceilings/cer.json`). **RU (the gated half): median CER 0.00705,
  p75 0.01683, p90 0.04391, n = 35** (`cells["P3/ru"]`, equal to the leg's own
  `by_language.ru.clean_nonfigure_*`, asserted by test). **EN: median 0.00230, p75 0.03478,
  p90 0.04765, n = 84** — near floor-saturation, so a ratio bar against it is undefined and the EN
  half stays **report-only**. ⚠ Rev 1 quoted "median CER 0.0000, 20/30 pages at exactly 0" as the EN
  reading; that is the **w1 leg on the `ocr-fable` EN pack**, a DIFFERENT object from P3's EN half —
  the two are quoted with their file, pack and n and are never pooled (⚠ CORRECTED Rev 2).
  **The sensitivity IS part of (c):** at a 0.00705 floor a `ratio-max` of 1.4× is an absolute move of
  ~0.0028 CER — about **three characters in a thousand**. Every ratio bound pinned at W8-4 states its
  absolute equivalent beside it.
* **The BOUND's DERIVATION, pre-registered here (Rev 2.1)** — because this is the only bar a FLIP
  would rest on, and a value chosen at 2b with both arms' numbers on the table is a bar chosen after
  the numbers (the E6 window-1 defect):
  1. at W8-4 step 2b, **before any candidate leg**, the INCUMBENT `km-ocr` is re-run **twice** over
     the same **35 gated RU pages**, same serve, cache-busted (`extra_body={"cache":{"no-cache":true}}`);
  2. **the replicate statistic is the one the BAR reads** ⚠ (corrected at fold-verify, R2-1): compute
     each replicate's **MEDIAN CER over the 35 pages** — `m1`, `m2` — and take the
     **replicate ratio = `max(m1, m2) / min(m1, m2)`**;
  3. the bound is **`ratio_max = max(1.4, that replicate ratio)`**, published with its **absolute
     equivalent** at the 0.00705 floor;
     ⚠ **Why not a per-page p90** (the Rev-2.1 wording, now withdrawn): the bar is a `ratio-max` on a
     **35-page MEDIAN**, and the replicate noise of a median is far smaller than the p90 of 35
     per-page ratios — a page pair at 0.001 vs 0.003 is a 3× ratio while the median barely moves, so
     a p90-derived bound would be set where the candidate **cannot fail it**: the mirror image of the
     E6 window-1 defect. It is also **undefined on this population**: F1 shows **6 of the 35 gated RU
     pages at CER exactly 0.0** (17 %), where a per-page ratio is 0/0 or a division by zero. The
     per-page spread **and** that zero-CER count are REPORTED beside the bound as diagnostics —
     **never as the bound**;
  3b. ⚠ **a replicate pair with `min(m1, m2) = 0` makes the bar REPORT-ONLY** — a ratio against a zero
     denominator is undefined, which is exactly why the EN half is already report-only (§5.1 (c));
  4. **the candidate's emissions are not an input to the bound at any step.** The bound is a property
     of the INCUMBENT's own noise; the candidate is only ever compared against it;
  5. if the two incumbent replicates cannot be run (plane, time), the bar is **report-only** — the
     1.4× convention alone is NOT a measured floor and does not become one by being written down.
  ⚠ 1.4× is a CONVENTION carried from Rev 1, not a measurement; step 3 is what can make it a bound.
  P2's tiers (`cells["P2/ru/*"]`): light 0.00618 (n 17), medium 0.05211 (n 3), heavy 0.10487 (n 12),
  severe 1.0 (n 23) — **P2's headline is not gateable** (45 % forced-failure by design, OI-288), only
  its clean/light tiers read. P1 (`cells["P1"]`) carries `by_tier` / `by_source_type`, **T2 /
  DIFFERENTIAL, directional only**.
* **(d)** D-IMPL-18's RU separation is the known-better/known-worse case: MinerU 0.723 vs
  dots 0.0042 / Qwen 0.0032. The metric separated a disqualifying arm from two passing ones.
  ⚠ **(d) holds at the DISQUALIFICATION scale only.** That separation is **~200×**, on SYNTHETIC
  renders; this bar operates at **1.3–1.4×**, where dots and Qwen already differed by ~1.3× with no
  evidence that the difference was not replicate noise. **Separation at the bar's operating scale is
  UNESTABLISHED**, and the incumbent replicate pair of the derivation rule above is precisely the
  missing evidence.

### 5.2 `wer_median` — REPORT-ONLY

Not gated. **(b)** dominates it: WER is tokenisation-sensitive and German/Russian morphology moves
it independently of transcription quality, exactly the asymmetry the language spot check's matcher
note names. It is reported beside CER because a CER/WER divergence is diagnostic (character-level
noise vs word-level omission), not because it decides anything.

### 5.3 `claim_recall_via_extractor` — **the bar that matters**; GATED only once (c) lands

> **RULED session 93 (D-IMPL-295), by citation — the bar's NAME and its two open questions.**
> **(i) D-O-4 (`[OPEN-9]`) = (4)+(1), fallback (3):** the reference shape is **P1's frozen
> `c3_claim_differential`** (trust **T2 / DIFFERENTIAL**, a directional-only label), **widened with the E5
> leg-2 extraction-silver intersection where the packs overlap**, with the **paired-agreement diagnostic**
> as the pre-registered fallback. **The bar is RENAMED `claim differential non-regression`** — every later
> reading, scorecard line and report says that and **never "recall"**: the reference is a DIFFERENTIAL
> between arms, not a fact gold, and the Rev-1/Rev-2 identifier `claim_recall_via_extractor` survives only
> as the code-level key. **(ii) D-O-3 (`[OPEN-6]`) = (1) IN-WINDOW — ⚠ an owner OVERRIDE of the lane's
> offline re-score:** the leg runs at **W8-4 step 3** with the extract engines served beside the OCR arms;
> **transport failures (timeouts, 408s) are CENSUSED OUT of the reading** and reported as their own count;
> **no `PENDING-CLAIM-LEG` verdict is pre-registered.** The owner's question — performance or quality? —
> was answered **quality** (claims lost/gained): contention moves the failure rate and the REPORT-ONLY
> throughput readings, never the quality reading. **(iii) D-O-6 (b):** this bar **JOINS the gated set**
> (§5.7b), its bound derived from the INCUMBENT's replicate spread at step 2b, candidate-blind.

* **bound kind:** `abs-delta`, non-regression — `candidate_recall − incumbent_recall ≥ bound`, with
  its own `tolerance` (the E6 tolerance shape: a breach within tolerance is a CONDITION, beyond it
  a NO-FLIP). **Never a `ratio-min`**: the denominator is the extractor's own recall, which moves
  with the prompt, so a ratio silently re-scales the bar every time v1.3 is touched. The bound and
  the tolerance are pinned from (c), not chosen here.
* **form:** run the **production extractor** (`km.claims.extract.extract_chunks`, cold registry,
  `reference_plane=False`, the E6 pre-registered call shape) over the canonical text each arm
  produced for the SAME pages, and score against the pack's Fable-silver **facts**, using the
  **pinned leg-2 structured matcher** (`eval/tools/fable_silver_leg2_pipeline.py:166-190`,
  D-IMPL-230) — not a re-invented containment matcher.
* **(a)** whether the OCR text still contains the facts the page asserts. **This is the only bar
  that measures what the SYSTEM loses**, which is the thing OI-11 is about; CER is a proxy for it.
* **(b)** the extractor's own recall (v1.3), claim density, chunking (a `figure-text` body is a
  hard packing boundary), the matcher's leniency, and **silver coverage** — P3 has one page with
  no silver at all (`03077465bf28-0104`), which must be excluded from BOTH arms or from neither.
* **(c)** ⚠ **Rev 2 — DOES NOT LAND, and §5.3 is therefore REPORT-ONLY at the pin.** Two reasons,
  both structural:
  1. ⚠ **This bar has no REFERENCE.** It is written as scoring "against the pack's Fable-silver
     **facts**" with the pinned leg-2 matcher — but **P1, P2 and P3 carry no facts**: P1 is a
     page-exact *pair* registry with no transcriptions, and P2/P3 carry Fable-silver **transcripts**.
     The leg-2 matcher's fact sets are the **E5 real-corpus extraction silver**, built over different
     documents. Owner decision `[OPEN-9]` (§9) settles what the reference is.
  2. The ceiling as drafted (the extractor's recall on P1's born-digital half) needs **extract-engine
     time**, which W8-3 has none of, or a claim-store read.

  **What Rev 2 DOES pin, as the candidate instrument:** P1's frozen
  `channels.c3_claim_differential` — the claim differential between the born-digital and scanned
  halves of the same document, where the born-digital half **is** the ceiling by construction
  (`ceilings/claim_differential.json`). Its **ADMISSIBILITY RULE is pre-registered here, before the
  numbers are USED** — and that is the accurate phrase, not "before the numbers were seen": the rule
  was written in the lane plan §4.1b, which quotes the frozen c3 readings beside it, so the 0.10 floor
  was chosen with those readings VISIBLE and before anything was scored against it. Stated plainly so
  no later reader has to infer it:

  | # | pre-registered | value |
  |---|---|---|
  | variant | which headline is read | `excluding_quarantined_halves` **and** `overall`, together — "report both or neither: the difference between them IS the quarantine's cost" (the report's own note). 6 pairs are quarantined |
  | tiers | which tiers may carry a bound | `light` and `medium` only; heavy/severe are reported, never bounded |
  | base rate | the minimum incumbent base rate below which the differential is **report-only** | **0.10** on `recall_strict` |
  | movers | held equal between arms, or the pair is not a comparison | the same `EXTRACTOR_VERSION`, the same scope cap, the same quarantine states, the same strata-gate posture |
  | name | what it is called | **"claim differential non-regression"**, `abs-delta`, **T2 / DIFFERENTIAL, directional only — never "recall"** |

  ⚠ **"CLEARS / does NOT clear the 0.10 floor" is ADMISSIBILITY language, never a verdict.** The floor
  decides whether a tier may CARRY a bound at all. It is the ONE threshold the (c) script emits, it is
  pre-registered, and it never reads as PASS or FAIL — keep it out of the readout vocabulary.

  **The frozen incumbent reading, under that rule:** `recall_strict` **0.05343** overall /
  **0.05516** excluding quarantined halves; `recall_surface` 0.06988; **light 0.10334 (CLEARS the
  0.10 floor), medium 0.05801 (does NOT)**; `matched_strict` 2,780 against `scan_only_keys` 23,516;
  `scope_states` scoped 35 / not_capped 32 / no_claims 2; advisory share **0.7786 digital vs 0.6364
  scan**, an asymmetry the report itself attributes to **the strata gate, not the OCR**. So **at most
  ONE tier (`light`) could ever carry a bound on this instrument.**
  ⚠ And this route closes the **ceiling** only: the ARM-side reading still needs the production
  extractor over each arm's canon, so it does not escape `[OPEN-6]`.
* **(d)** P1's digital/scan pairs ARE the known-better/known-worse case by construction.
* **⚠ cost:** this is model time on the extract engines during an OCR window. If the plane cannot
  serve both, this bar becomes an **offline re-score of frozen canon** in the following session and
  the bake-off's verdict is `PENDING-CLAIM-LEG` — the E6 `SWAP-PENDING-W2` shape. It is never
  silently dropped.

### 5.4 `runaway_rate` — `abs-max` per class; REPORT-ONLY at the pin until (c) lands

* **form:** per-page rate of each member of the **CLOSED runaway vocabulary** (D-IMPL-262), each
  named by its instrument: `repetition_detected` (the vLLM scheduler's abort), `incrementing_drift`
  (`km.ingest.ocr_drift`), `length`, `repetition`/`low-entropy` (`normalize.detect_degenerate`).
  Plus `empty_output_pages` and `near_blank_pages` (OI-257's class and its strict subset — both,
  because an arm that turns empty pages into three-character pages has fixed nothing).
* **(a)** the arm's decoding stability on a degraded page.
* **(b)** the tier mix of the pack (**P2 is 45 % forced-failure by design — do not gate on P2**),
  `max_tokens`, and `repetition_detection`. The scorer's `RUNAWAY_REASON_ALIASES` is the SECOND
  reader; the emitter never double-maps.
* **(c)** ✔ **Rev 2 — the COUNTS land; the BOUND does not** (`ceilings/runaway.json`).
  ⚠ **On the gated (clean, non-figure) population the incumbent floor is ZERO on every class**:
  119 pages, `runaway_reason` None ×119, `finish_reason` stop ×119, near-blank 0, empty-output 0,
  escalated 1. An `abs-max` non-regression bar on a **0/119** floor has no tolerance derivable from
  the incumbent side — one page breaches it (0.84 %) — and (d), OI-288's separation, lives on the
  **severe** tier this form excludes.
  **The ZERO-FLOOR TOLERANCE RULE, pre-registered here:** (i) the floor is stated with its n;
  (ii) on a zero floor the form is a **COUNT bound with its n** (`candidate_pages − incumbent_pages ≤ k`),
  never a rate; (iii) ⚠ **`k`'s DERIVATION is pre-registered (Rev 2.1) and does NOT read the
  candidate**: at W8-4 step 2b the **INCUMBENT** is re-run over the pilot pages and
  `k = ceil(incumbent_pilot_count × 119 / n_pilot) + 1`, floor **1**, scaled to the gated population.
  ⚠ **That scaling ASSUMES the pilot's TIER MIX equals the gated population's** — and the pilot pages
  are by construction the ones EXCLUDED from the scored arms, so the assumption is not free. At 2b the
  pilot's tier composition is recorded beside `k`; if the mixes differ materially, `k` is derived
  PER TIER or the class stays report-only (fold-verify note on MINOR-8).
  **The dots pilot only shows the class is REACHABLE at all; the dots count is never an input to `k`.**
  If the incumbent pilot cannot be run, the class stays **report-only** — a `k` fitted to the
  candidate's own emissions would be the E6 window-1 defect in a new costume; (iv) until (iii) lands,
  §5.4 **does not count toward §5.7's breach budget**; (v) escalation is reported separately and
  never gated.
  ⚠ **The class carriers differ by file and are never pooled:** P2's leg sample (F2, 58 pages) reads
  `near_blank` **16** and non-null `runaway_reason` **11** (`repetition_detected` 9, `length` 2);
  P2's pack population (F4, 125 pages) reads `ocr_abstained` **16**, `ocr_near_blank` **0**,
  `ocr_runaway_reason` **10** (`repetition_detected` 6, `length` 3, `low-entropy` 1) — different
  names, different denominators. P1 reads `ocr_runaway` on **40 of 910** pages (860 scored,
  50 quarantined). The script names the flag and the denominator in every cell.
  ⚠ Also pinned: F1's page rows carry **no `tier` key** (its top-level `tier` is `tier2`, the E6 leg
  tier), so "light/medium" is a **JOIN to the pack manifest by `page_id`** — and the two families
  spell `page_id` differently (`<sha[:12]>-<NNNN>` in the E6 legs, `<sha256>:<NNNN>` in the silver
  page-scores). A wrong join key yields a silent n = 0, not an error.
* **(d)** OI-288's severe tier separates arms loudly; the light/medium tier is where a
  non-regression bar is meaningful.

### 5.5 `reading_order` — **REPORT-ONLY** unless `[OPEN-4]` adds the control arm

> **RULED session 93 (D-IMPL-295, D-O-2 = (1)): REPORT-ONLY stands, and NO third control arm is built.**
> The bar is report-only by construction either way (the incumbent has no block structure to order), so
> the ruling decides only the build. **The route back to a gated reading is NAMED and pre-registered:**
> option (2) — a third control arm (dots layout JSON scored WITHOUT the reordering pass, or Qwen output
> passed THROUGH a layout-free order) — which would make the bar compare MODELS rather than "has a
> reordering pass" vs "has none". Nothing else re-opens it.

* **form:** on P1's **multi-column pages that also carry running furniture** (the S75 census
  population, `eval/reports/session-75/l5/multicol_census.py`), the fraction of pages whose emitted
  block order matches the digital half's reading order under a pinned sequence metric (Kendall
  tau-b over aligned blocks, ties broken by the Wave-2 stable-last contract).
* **(a)** whether the arm's layout model puts the header first, the footer last, and a
  column-spanning block in its own row (D-IMPL-263 fixes (i) and (ii)).
* **(b)** the block aligner, the 8-unit tolerance (**computed**, not assumed — a committed Δy1
  census over the 15 frozen dots fixtures), and the seven named residuals in `_reading_order`'s
  docstring.
* **(c)** ⚠ **OWED** — and the structural reason this is report-only **by default**, not pending a
  ruling: `_reading_order` runs **only inside `dots_json_to_markdown`** (`ocr_normalize.py:360`),
  i.e. it is code on the HYBRID path only, while Qwen-only emits free-form markdown with **no
  reordering step at all**. The metric therefore compares "a layout model *plus* a reordering pass"
  against "no reordering pass" — **a reading more sensitive to the implementation than to the thing
  measured**, which the session-70 rule says **is not a criterion**: *record it as report-only*. A
  hybrid win here is close to guaranteed by construction.
* **(d)** ⚠ **the D-IMPL-263 demonstration is (d) for the PASS, not for this bar.** Its 4/6 → 0/6
  separates *before vs after the reordering pass*; it says nothing about *dots vs Qwen*. This bar
  has **no (d) at all** as drafted.
* **(c) Rev 2 — the INCUMBENT side is UNDEFINED, and the OI-256 census is RECORDED.**
  The incumbent emits **no block structure at all**, so its reading-order value is not low, it is
  **not a value**; and the silver that would adjudicate an order is line-free (§3b). Two readings are
  recorded instead, both report-only:
  - **the multi-column incidence census (OI-256)**, re-run at `main` `f5ae1c07` with the committed
    S75 instrument `eval/reports/session-75/l5/multicol_census.py` (PyMuPDF blocks, a
    whitespace-gutter column test, furniture = an 8 %-band block whose digit-masked text recurs on
    ≥ 3 pages): **27 documents, 418 OCR-bound pages, 39 multi-column, 27 multi-column with a band
    block, 20 multi-column WITH recurrence-verified running furniture, 4/27 documents**
    (EPAImportRequirements 1/20, GlassandSteel_UserManual 13/20, Probability_Review 1/12,
    interim-clinical-considerations 5/20) — reproducing the S75 reading exactly. The OI-11 row's
    older "14/27 docs and 90/441 pages" figure remains **UNVERIFIABLE** (its reproductions do not
    exist); **the DIRECTION of the original finding stands, its MAGNITUDE does not.**
  - **the pack-side incidence**: `layout_class == multi_column` is **3 pages in P2 and 3 in P3** —
    six pages in the whole gated substrate.
* **Route back to GATED:** `[OPEN-4]`'s third control arm — the dots layout JSON scored **WITHOUT**
  `_reading_order`, or Qwen's output passed **through** an equivalent order — which turns the
  comparison into one between models. Until that arm exists the bar is **report-only and is NOT
  counted in §5.7**.

### 5.6 `throughput_pages_per_hour` — `ratio-min` at the per-ENGINE cap; REPORT-ONLY until (c) lands

> **Report-only client census (Rev 2.3, session 94; lane P finding C6, owner-ruled D-IMPL-297).** `km-ocr` has
> **two** clients and the routing rule (§2a) governs only one. Over the E-final window the `figure` stage issued
> 3,040 requests / 412,421 client-outstanding seconds against the `ocr` stage's 1,610 / 147,285
> (`eval/reports/session-92/w8-3/lane-P/census-C-requests.md`), i.e. `figure` is ~74 % of the engine's outstanding
> seconds. `src/km/ingest/figure_stage.py:1109` calls `llm.ocr_page` with no `model=` and its `**llm_kwargs` carries
> `read_timeout_s` only, so it always reaches `km-ocr`; no `[ocr].hybrid_*` key reaches it. A hybrid FLIP therefore
> moves at most the `ocr` client's share, and on a `Picture` page it adds a call. **This census is report-only**: no
> bar, no threshold, no verdict, no `km.strata_gates` row, and it does not join §5.7b's gated set. Its purpose is to
> keep §5.6's throughput reading and the step-3 readout from being read as if `ocr` were `km-ocr`'s whole load.

* **form:** pages/hour per stream at `streams == width == 8 × served engines` (the per-engine cap,
  D-IMPL-216 — never 2×). A file whose `streams != width` is **VOID, not slow**.
* **(a)** the arms' decode cost per page. The hybrid is **two model calls on a figure page and one
  on every other**, so its throughput is a *mix* property, not a model property.
* **(b)** the pack's figure-page fraction (which sets the re-route rate), engine co-residency, and
  whatever else the plane is serving. D-IMPL-18's 1.4× was measured on a synthetic pack with a
  known figure fraction; a real-scan pack with more figure pages narrows or erases it.
* **(c)** ⚠ **Rev 2 — DOES NOT LAND; §5.6 is REPORT-ONLY at the pin.** Three holes, all measured:
  1. the only frozen incumbent legs ran at **`width = 1`** (P3) and **`width = 1`** (P2), while this
     bar pre-registers `streams == width == 8 × served engines`. **There is no frozen 8-wide
     incumbent km-ocr throughput reading anywhere.**
  2. **no frozen P1/P2/P3 emission file carries a per-page latency or a completion-token count.**
     (⚠ `ocr_tokens` / `silver_tokens` are WHITESPACE token counts feeding the WER denominator, and
     `max_tokens` is the cap — none of them is a cost term.) The only per-attempt `latency_ms` lives
     in the HOST-LOCAL, untracked gateway ledger; **lane O commits no ledger slice**, and the
     `eval/reports/session-76/d2/gateway-ledger/` precedent is named for W8-4, not taken here.
  3. ✔ **`[OPEN-8]` LANDS, and its answer removes the mix term**: the figure fraction is **0/58 on
     P2** and **0/120 on P3** (`ceilings/figure_fraction.json`; P3's *population* is 111/528
     figure_heavy but its **sample** is zero — never quote the population as the pack). So on both
     silver packs the hybrid **never re-routes**: it is a pure-dots, one-call-per-page arm there.
     **P1's figure fraction is UNKNOWN from committed files** — no figure flag exists in `pairs.json`,
     `dispositions.json` or the frozen report; the only per-page record is host-local and untracked
     (`/srv/km/derived/pagetext/<sha>/NNNN.json` `figures[]`, 1,614 of 5,523 page files on this host).
     It is reported as unknown, never imputed.

  ⇒ **The throughput comparison is a W8-4 in-window reading on both arms, or it is nothing.** If
  W8-4 wants a per-page cost reading, the emitter shape to copy is
  `eval/reports/session-65/e9-b2/p-ocr/raw.jsonl`'s (`completion_tokens`,
  `completion_tokens_source: "gateway-usage"`) — the E6 OCR arm emitter records neither.
* **(d)** the Wave-2 reading separates 143 pg/hr from 101 pg/hr on the same hardware.

### 5.8 `table_span_fidelity` — the TABLE HYPOTHESIS (Rev 2, OI-11 carrying OI-253). **REPORT-ONLY — a diagnostic**

> **RULED session 93 (D-IMPL-295, D-O-5 (`[OPEN-10]`) = (3)): P4 carries BOTH halves, NEVER pooled.**
> Half 1 — the **14 real table pages**, reference: the **Fable-silver transcripts**. Half 2 — a **scan-sim
> render of the byte-pinned T4 `c2-duty-matrix-en.pdf`**, reference: **`generator-manifest.json`'s DECLARED
> cell structure**, never the parsed GFM (the GFM writer is the thing under test). The two halves are
> scored and reported **separately**, with no pooled number anywhere. **The table question stays
> REPORT-ONLY — a diagnostic** (D-IMPL-278 decision 1), and **the span-preserving writer is the OI-253 /
> W8-6 BUILD question** (§10), not a bake-off deliverable.

**The baseline being re-asked.** T4 (D-IMPL-229, `eval/reports/session-59/t4-comparison.md:33`):
*"**0/24 recall — TOTAL loss, every format (DOCX, HTML, PDF), both arms.** The `rows_to_gfm`
colspan/rowspan collapse destroys column semantics beyond what any prompt-side context can recover."*
The denominator 24 = 8 gold facts × 3 format variants of `c2-duty-matrix-en`; trust **synthetic**;
the two arms were `v1` vs `v1-thi` (`table_header_injection`), i.e. a **prompt-side** pair — which is
why the record says no prompt recovers it.

**The hypothesis.** "dots emits table HTML" (wave plan §4 lane O) — a carrier that could take
colspan/rowspan through where the GFM writer cannot.

**Three separable questions; only ONE is about dots.**

| # | question | measurable | disposition |
|---|---|---|---|
| **T-a** | does dots' layout JSON emit `Table` HTML that **carries span attributes** on a real scanned merged-cell table? | only from dots emissions ⇒ **after Swap 2** | W8-4 step 2b pilot; **report-only** |
| **T-b** | does the pipeline **PRESERVE** them today? | **NO — established now, no plane** | **report-only**, pinned by fixture |
| **T-c** | would a span-preserving writer recover the C2 facts? | a BUILD question | **OUT OF SCOPE** — OI-253 / W8-6, not this flip |

**T-b, from code at `main` `f5ae1c07`, pinned by a fixture test:** the served dots prompt
(`km.ingest.ocr.DOTS_LAYOUT_PROMPT`) asks for `Table` text "as HTML"; `dots_json_to_markdown`
converts it immediately (`src/km/evalx/ocr_normalize.py:369-370`); `html_table_to_gfm` (`:46-71`)
**honours `colspan` by REPEATING the cell text** and **IGNORES `rowspan`** (its own docstring,
`:50-53`); GFM has no span concept, so whatever dots emits is **flattened before canon**.

⚠ **THEREFORE: A FLIP DOES NOT FIX C2** (§10). The licensed act is one boolean on the OCR path; C2
was measured on the **born-digital parse** path — `src/km/ingest/parse.py:252` `rows_to_gfm`, which
"has no colspan/rowspan concept" — which no `[ocr].hybrid_enabled` value touches.

**The instrument, and why it is report-only.** `km.evalx.scoring.ocr`'s `table_cell_f1` is a **pooled
multiset** of GFM cells per page: pooling destroys row/column association, so it **cannot see a
merged cell**, and colspan repetition **inflates** the multiset on both sides. A span-aware reading
needs a metric over the PRE-conversion HTML, which exists only after Swap 2. Under D-IMPL-278
decision 1 (**a diagnostic is not a gate**) §5.8 carries **no bound, no threshold and no gate row**,
and **never enters §5.7's budget**: a table win is never a reason to flip.

**What is read at W8-4, and on what.** ⚠ **Rev 2 census (`eval/packs/ocr-bakeoff/census/table.json`):
of the 14 real `layout_class == table` pages (P2 7, P3 7), ZERO carry a parsable GFM table in their
silver — because the silver itself is line-free and pipe-free** (§3b). So on **P4a** the reading is
**incidence and the structural fact only**; the paired before/after on the exact facts the 0/24
number is about is possible **only on P4b**, against `generator-manifest.json`'s declared cell
structure. The two halves never pool, and P4b's number carries the **`synthetic`** label.

### 5.9 OCR RECALL ON HARD PAGES (Rev 2, OI-257 + OI-258 as ONE question block). **REPORT-ONLY**

Both rows are merged into one block by the registry's own instruction ("merged with OI-258 into ONE
'OCR recall on hard pages' question block").

**(i) Abstention vs recall (OI-257).** Substrate: on the RU scan-converted sample **16 pages came
back near-blank (0 OCR chars); 3 genuinely unreadable, 12 carried 101–1,861 characters each of text
the blind Fable reference recovered**, 1 had 77 chars; tier-correlated (severe 21/49, heavy 5/21,
light+medium 0/55); `ocr_conf` does not flag it. Every existing guard keys on decode termination or
entropy — **none is a recall check**.
*The pre-registered question:* on the incumbent's abstained / near-blank set, **does the candidate
return partial text where the incumbent returned nothing** — `recovered_chars` per tier, with the
silver as denominator, reported **beside** the page count (Rev 1 §5.4: "an arm that turns empty pages
into three-character pages has fixed nothing").
*(c):* the denominator **is 16 pages, 12 of them with recoverable content, all RU, tier-skewed** —
that is the entire population. **A bar over 12 pages is not a bar: report-only**, pre-registered as a
directional reading. If the reading supports it, a decode-policy or retry change follows **under
D-IMPL-191, at W8-4, never here**.

**(ii) Dense-list line dropping (OI-258).** Exemplar: a clean light-tier page
(`e3b8d244699c:0008`, **in P2**, a dense reference list) lost ~8 interleaved entries at `ocr_conf`
0.995, no runaway flag, no near-blank flag; the dropped lines include pure-Latin entries, so it is
layout/density-driven.
*The detector, pre-registered before it ran* (`scripts/oi11/census.py dense-list`): a page is a
**dense list** iff ≥ **0.60** of its non-blank silver lines are list-like **and** it has ≥ **12** of
them; "list-like" = a markdown list marker, or a year / ordinal in the first 24 characters; "line" =
a maximal run of non-newline characters in the silver transcript; sweep over {0.50, 0.60, 0.70} ×
{8, 12, 16}; the exemplar is the **positive control**.
*(c):* ⚠ **REFERENCE-BLOCKED, measured.** Every silver transcript in both packs is a **single line**
(0 of 58 and 0 of 119 carry a newline), so line-level recall is unmeasurable against this reference
**at any parameter** — the sweep is uniformly 0, and that 0 must **never** be read as "no dense-list
pages". The exemplar is not flagged **because its silver is ONE line of 3,386 characters (5,829 UTF-8 bytes — the text is Cyrillic)**, and the
detector was deliberately **not** retuned to force a hit. OI-258 needs a **line-structured
reference** (a purpose-built dense-list pack, or the born-digital half of a differential pair) before
it can be scored — recorded as `[OPEN-11]`.

### 5.7 Verdict rule (form) — deliberately LAST, after every bar including Rev 2's §5.8 and §5.9

**The gated set is at most four, and `reading_order` is NOT among them** (§5.5). A bar enters the
set only when **its own (c) lands** (§5's rule), so the set is exactly:

| bar | in the set when | counts toward the "at most one breached" budget? |
|---|---|---|
| RU clean-tier CER (§5.1) | its (c) lands | **yes** |
| runaway classes (§5.4) | its (c) lands | **yes** |
| claim recall (§5.3) | its (c) lands (or the leg defers → `PENDING-CLAIM-LEG`) | **yes** |
| throughput (§5.6) | its (c) lands | **NO — never.** Throughput is a *mix* property (the hybrid pays two calls on a figure page and one elsewhere), so a throughput breach is reported and may inform the owner's decision, but it never consumes the quality breach budget and never on its own blocks a FLIP |
| WER (§5.2), reading order (§5.5) | never | report-only |

`FLIP` requires: **RU clean-tier CER non-regression**, **no runaway-class regression beyond
tolerance**, **claim-recall non-regression** (or `PENDING-CLAIM-LEG`), and **at most one** of those
gated bounds breached *within its own tolerance* (the E6 `swap_with_conditions` shape). A
reading-order-only win is **never** sufficient — it is not a gated bound at all, for §5.5's reason.
Any VOID or WITHHELD gated leg ⇒ **NO-FLIP**, never a partial flip.

> ⚠ **CORRECTED Rev 2.1, by citation.** The clause above is Rev 1's, written when three bars were
> expected to be gated. Under Rev 2 the runaway class and the claim bar are **NOT gated** (§5.4,
> §5.3), so read literally it would make a FLIP unlicensable in principle rather than unlicensed on
> the evidence. **The operative rule under Rev 2 is:**
> **FLIP requires non-regression on EVERY bar in the gated set as §5.7b defines it at the pin** —
> each against its own pre-registered bound, with at most one breached within its own tolerance —
> **and the report-only readings recorded beside the verdict, never substituting for it.** A bar that
> is report-only cannot block a FLIP and cannot support one. Any VOID or WITHHELD gated leg ⇒
> **NO-FLIP**. If the gated set is EMPTY at the pin, the window produces a readout and **no flip is
> licensable** — which is Rev 1's own warning below, unchanged.

⚠ **And under §5's own rule, a bar whose (c) is not computed before the pin is report-only.** With
`[OPEN-2]` open today that would leave the gated set **EMPTY** and the run unable to license a flip
at all. Closing `[OPEN-2]` is therefore not paperwork — it is the precondition for this window
having a verdict.

### 5.7b Rev 2 — THE GATED SET AS IT STANDS, stated plainly before the pin

The incumbent-side (c)s are computed (§5). Applying this section's own rule to what they say:

| bar | (c) status after Rev 2 | in the gated set at the pin? |
|---|---|---|
| **RU clean-tier CER** (§5.1) | ✔ landed — median **0.00705**, n **35** | **YES** — the one bar that is gated today |
| **runaway classes** (§5.4) | counts landed; **the incumbent floor is 0/119**, so no tolerance is derivable | **NO, not yet** — enters only if the INCUMBENT's 2b pilot re-run derives `k` (§5.4 (iii)) |
| **claim differential** (§5.3) | ✘ — **no fact reference on P1/P2/P3**; the c3 route is pinned but needs `[OPEN-9]`, and its arm side needs `[OPEN-6]` | **NO** — report-only unless both are ruled |
| **throughput** (§5.6) | ✘ — no 8-wide reading, no latency/token fields, mix term 0 on both silver packs | **NO** (and it never consumed the budget anyway) |
| WER (§5.2), reading order (§5.5), tables (§5.8), hard-page recall (§5.9) | — | **NO — report-only by their own construct arguments** |

⚠ **So, as Rev 2 stands, the gated set is ONE bar: RU clean-tier CER on 35 SYNTHETIC
light/medium-degraded pages, at a floor of 0.00705 where a 1.4× ratio is ~3 characters in a
thousand.** That is what a FLIP would rest on.

**This is owner decision `D-O-6`** (lane plan §9), and its options are:
**(a)** accept it — a FLIP may rest on one synthetic-tier bar;
**(b)** rule `[OPEN-9]` + `[OPEN-6]` so the claim differential joins the gated set;
**(c)** wait for W8-4 step 2b to pin the runaway `k` (§5.4) so that class joins;
**(d)** add a REAL-SCAN gated population at W8-4 (P2's light/clean tier, or a purpose-built pack) so
the gated set is not measured on the simulator alone.

> **RULED session 93 (D-IMPL-295, D-O-6): (d)+(b).** **(d)** a **REAL-SCAN gated population is ADDED at
> W8-4** — P2's light/clean tier, or a purpose-built pack — so the gated set is not measured on the
> simulator alone; **and (b)** the **claim differential non-regression bar (§5.3) JOINS the gated set**,
> its bound derived from the **INCUMBENT's replicate spread at step 2b** (candidate-blind) and computable
> in-window under D-O-3 (the claim leg runs in-window) and D-O-4 (its reference shape). **The synthetic RU
> clean-tier CER bar STAYS gated.** ⚠ **So the GATED SET AT THE PIN is: {RU clean-tier CER (synthetic
> light/medium) · claim differential non-regression · the REAL-SCAN population added at W8-4}** — the
> table above is superseded on those two rows by citation, nothing in it is deleted. The runaway class
> (§5.4) still enters ONLY if 2b's incumbent pilot derives `k` (`[OPEN-12]`); throughput, WER, reading
> order, tables and hard-page recall stay report-only by their own construct arguments. R39.

**The lane's recommendation: (d), with (b) beside it.** The bake-off is titled "on REAL scans"; a
FLIP resting on 35 synthetically degraded pages is the thing that title says it is not. (b) adds the
only bar that measures what the SYSTEM loses. (a) is defensible only if the owner explicitly accepts
a one-bar, synthetic-substrate licence, and (c) alone does not fix the substrate.

---

## 6. Arm B — in-page figure localisation (OI-45 residual 1), scored separately

**The question, exactly:** on a scanned page whose *text* is fine, does dots emit a `Picture` box
that is good enough to CROP a figure from?

* **Instrument:** **box IoU** of each dots `Picture` bbox against the A8 figure exports for the
  same page — `documents.meta.figures` / the `[[FIGURE …]]` token geometry produced by the A8
  build (D-IMPL-257/259). **⚠ The reference has a known limit and it is the whole difficulty:**
  A8 v1 exports a figure only when the page's transcription **abstained or was near-blank**, in
  which case the figure IS the whole page — so a whole-page reference box makes IoU trivially high
  and measures nothing. **The reference population must therefore be pages where a figure is
  genuinely sub-page**, and `[OPEN-5]` owns constructing it (candidate source: P1's born-digital
  halves, whose embedded raster/vector figure bounds are extractable with PyMuPDF and are
  *page-exact by construction* — the same argument that makes P1 a differential pack).
* **Form of the reading:** `localisation_precision` / `localisation_recall` at IoU ≥ 0.5, plus the
  IoU distribution; **and separately** the `Picture`-flag page classifier's precision/recall, which
  D-IMPL-18 measured at 100 % / 0 % false-positive on synthetic pages and which is the claim most
  likely to survive.
* **(b)** what else moves it: coordinate-space normalisation between dots' bbox convention and
  PyMuPDF page units, DPI of the render, and the caption-inclusion convention (does the box include
  the caption? — **pre-register one answer and apply it to both sides**).
* **This arm writes no bar that gates anything.** Its output is a BUILD decision: either
  "in-page localisation is implementable on dots boxes" with the measured quality, or it is not.
* **It runs even if arm A says NO-FLIP** — the two are independent (§1).

### 6b. `[OPEN-5]` — the reference population EXISTS. Rev 2 census

Run by `scripts/oi11/census.py figure` (committed, offline, report-only; output
`eval/packs/ocr-bakeoff/census/figure.json`). **The rule was pre-registered before the census ran**
(lane O plan §3.5): a figure is **sub-page** iff its bbox area is **≥ 0.01 and ≤ 0.60** of the page;
both caption conventions are computed (caption-excluded = the bbox as emitted; caption-included =
the bbox unioned with a text block starting within **0.03** page-height below it); the sweep is
{0.50, 0.60, 0.70} × {0.005, 0.01, 0.02}. Graphics are **embedded image placements**
(`page.get_image_info()`); vector drawings are a NAMED option (`--with-drawings`), off by default,
because table rules and borders are not figures.

⚠ **A sub-page image is not automatically a figure.** A running logo, a header band or a footer
graphic is sub-page, page-exact and utterly uninteresting to arm B. So the census applies the OI-256
census's own recurrence rule to graphics: **a sub-page image whose bbox signature (rounded to whole
points) recurs on ≥ 3 pages of the SAME document is FURNITURE**, not a figure. Both counts are
emitted; neither is hidden.

| population | pages | with a graphic | sub-page RAW | **sub-page AFTER the furniture filter** | caption-included |
|---|---|---|---|---|---|
| **pack-restricted** (the row arm B draws from: `excluded` pairs dropped, `excluded_pages` skipped) | **1,726** | 867 | 622 | **462** | — |
| unrestricted (every page of every born-digital half) | 1,749 | 887 | 622 | 462 | 636 |

**160 of the 622 raw pages (25.7 %) are furniture**, and it is concentrated: `energy_ru_govt-energy-report`
**107 → 1** (a 150×37 pt footer graphic on 93 pages), `conversions-fr-webinar` **34 → 11** (a 78×78 pt
corner logo), `Bitwig_Studio_User_Guide_en_53` **425 → 394**. Recurrence sweep (pack-restricted):
**432** at `recur_min = 2`, **462** at 3, **488** at 5 — the knob moves the page count by ~13 %.
26 documents inspected; **`week-1-slides` is excluded** by owner decision D-11 (1,532 slide pages that
would otherwise dominate the census). Area sweep, in BOXES: **919** in `[0.01, 0.60]`, **958** at
`[0.005, 0.60]`, **740** at `[0.02, 0.60]` — a **~1.3×** spread, i.e. the area knob is comparatively
insensitive on this corpus; it is pinned anyway, because a parameter chosen at readout is a parameter
chosen after the numbers. *(Every figure in this paragraph is a cell of the committed
`eval/packs/ocr-bakeoff/census/figure.json`, and a test asserts each one equals the cell it names.)*

⚠ **BOTH bias directions, because neither population is neutral:**
1. **with furniture IN**, a dots `Picture` box that CORRECTLY ignores a running logo scores as a
   **MISS** ⇒ **recall biased DOWN**;
2. **with graphics restricted to embedded raster images** (vector drawings off by default — table
   rules and borders are not figures), a chart drawn as vector paths is **absent from the reference**,
   so a correct `Picture` on it scores as a **FALSE POSITIVE** ⇒ **precision biased DOWN**.

(1) is what the filter removes. **(2) remains and is not corrected for** — it is reported beside every
arm-B number, and a future `--with-drawings` population is the only thing that would settle it.

⇒ **`[OPEN-5]` is answered: the population exists — 462 pack-restricted pages after the furniture
filter (622 raw)** — it is page-exact by construction, and arm B has a denominator. **Arm B's
denominator is the FILTERED population.** The pack is frozen at W8-4 step 2b with the rest; the
caption convention pinned for scoring is **caption-excluded**, applied to both sides.

---

## 7. What is written to the database: **NOTHING**

* Production `km` is **neither read for measurement nor written**. Bounded read-only probes are
  allowed under OI-201's rules (`SET LOCAL statement_timeout`, index-backed, LIMIT-bounded) for
  identity and idle checks only.
* Any leg that needs a database uses a **throwaway `km_ocr`**, created and dropped **only** by the
  operator runline that `scripts/ocr-bakeoff/prepare-db.sh` prints — the E6 `prepare-db.sh` pattern
  (`scripts/e6/prepare-db.sh`), including: the census refuses any other DSN, `run-arm.sh` calls
  `prepare-db.sh` **itself** (pre-running it makes the precondition refuse), and the operator's
  `dropdb`/`createdb` runline is the only DB act. **Cloning is a recipe, not a `createdb`**
  (`docs/runbooks/restore.md` §3): `createdb -O km -E UTF8 -l C.UTF-8 -T template0`, extensions as
  postgres before loading, encoding asserted.
* ⚠ **CORRECTED Rev 2 — OI-319 route (a) is BUILT, so this is no longer a hand rule.**
  `eval/tools/ab_extract_driver.py` now pins each document's extract engine from its **CONTENT
  sha256** (`pin_endpoint(key, endpoints)`, an opaque key; manifest marker
  `"sha256(doc_sha256)[:8] % n_endpoints (content-keyed, stable across databases)"`), and the two
  campaign runners partition their lanes with the **same** key (`DocPlan.doc_sha256` /
  `SliceDocPlan`, `assign_lanes`), pinned equal by test across two different `doc_id`s. A fresh
  throwaway database therefore no longer re-pins the engine.
  ⚠ **It does NOT retro-fit a FROZEN arm:** every arm on record (session-59 `v1`, session-76/77 D2)
  was pinned by `doc_id`, and those pins are reproduced **only** with `--endpoint` from
  `scripts/a8/v1_endpoint_pins.py`, which stays the required procedure against them. The
  non-model mechanism that catches a forgetful operator is unchanged: `eval/tools/t4_score.py`
  REFUSES at **exit 2** on an endpoint-pin mismatch between the arms of one document.
* *(Rev 1, superseded by the line above)* A comparison arm on a throwaway DB must pass `--endpoint`
  per document from the frozen arm's pins (OI-319) — fresh `doc_id`s re-pin the engine.
* **No gate row is written by this run.** The bake-off decides a `km.toml` lever, not a stratum's
  trust.
* **Never point `pytest` at `km_ocr`.**

---

## 8. Run choreography

| step | actor | act |
|---|---|---|
| 0 | **owner** | serve `km-ocr-dots`, route it at the gateway, add it to the key's `allowed_models`, **AND land `[OPEN-0]`: the `[dispatch.engines]."km-ocr-dots"` row with its GPU placement and cap, then restart `km-dispatch` with `km` job-idle.** **This is the item's first step.** Record the five-key attestation for both OCR aliases |
| 1 | controller | **ASSERT, never print** (OI-372): the **acceptance check A1–A8 of §4b**, in full — the gateway route, both family-correct cache-busted probes, the `[dispatch.engines]` + `[hosts.*]` rows, `km-ocr-dots` in `km-dispatch`'s `GET /status` engine list with a non-zero cap after a job-idle restart, `allowed_models`, the recorded GPU-placement consequence, the five-key attestation for both aliases, and the records edits. **Exit non-zero on any of them** — a missing dispatcher row is a 409 → `EngineNotServed` on page 1 of the arm, not a slow start |
| 2 | controller | **D-IMPL-183 pre-execution review** of this file (the run is > 1 h) → fold → **PIN** in a commit tagged `oi11-pin-bakeoff`; from that commit, no edit to this file or to any pack |
| 3 | controller | INCUMBENT legs (`hybrid_enabled = false`), scored BEFORE `pinned_utc`, on P1 / P2 / P3 |
| 4 | controller | flip `[ocr].hybrid_enabled = true` in the **run's** config (never production `km.toml`), `arm-register` the HYBRID arm, re-read identity, run its legs on the identical page sets |
| 5 | controller | arm B (§6) on the same emissions — **no new model time** if the dots layout JSON is checkpointed in step 4's `raw.jsonl`, which it must be |
| 6 | controller | scorecard; construct-validity read of each bar against its own (c); readout with the three trust labels intact |
| 7 | **owner** | the FLIP decision. A `hybrid_enabled` flip is a `km.toml` change ⇒ the full worker restart runline, and a persisted marker on a **byte-distinct** document |

**Drain/wake discipline (OI-344):** the report is the turn's FINAL text and the wake signal is a
tracked background `sleep N` launched BEFORE it. Never `ScheduleWakeup`.

---

## 9. OPEN — owed BEFORE the pin, by whom

| # | owed | owner |
|---|---|---|
| `[OPEN-0]` | ⚠ **BLOCKING, and the OWNER's: the dispatcher must know the engine.** A `[dispatch.engines]."km-ocr-dots" = { capability = "ocr", … }` row, **its GPU placement and the per-GPU ceiling consequence** (gpu-b already carries `km-extract-2` + `km-ocr`; ceilings are per GPU / per engine), and a `km-dispatch` restart with `km` job-idle. Without it `/acquire` returns 409 → `EngineNotServed` → an unclassified transport failure on page 1 (§4). Asserted by §8 step 1 | **owner**, at the serve |
| `[OPEN-1]` | **⚠ CORRECTED Rev 2 → §4b (ELEVENTH route / ELEVENTH name; CLAUDE.md says TEN).** Rev-1 text kept: **`km-ocr-dots` is a TENTH stable name.** **CLAUDE.md:115** says *nine*; `docs/model-mapping.md` does not say "nine" and carries no dots row at all — both need the edit, and the earlier draft's "CLAUDE.md and model-mapping say nine" was wrong about the second (review r1 MINOR 8). The route-table change lives in the owner's separate LiteLLM project; the AgentKM-side records change (a model-mapping row for the alias + CLAUDE.md's model-access paragraph) must land in the same session the alias is served, or the next reader is right to treat a `km-ocr-dots` call as a violation | controller, at the serve |
| `[OPEN-2]` | Every **(c)** in §5 — the ceiling/floor of each bar under the arms' REAL emissions, from frozen logs, by a **committed script**. A bar without its (c) is **report-only** at the pin. This is the E6 window-1 lesson and it is not negotiable | controller, before the pin |
| `[OPEN-3]` | Confirm the **no-new-soak** decision (§4). If the hybrid arm's legs run longer than ~30 minutes of continuous load, or if `km-ocr-dots` is a first-ever serve of that engine on this host, a round-1b-shaped soak (`--minutes`, its thirteen refusals) is required instead. **RULED session 93 (D-IMPL-295): D-O-1 = (1) NO NEW SOAK** — attestation + before/after identity reads only; neither trigger fires; the OI-289 per-serve soak precondition riding OI-382's serve step is WAIVED for this serve. ⚠ an owner OVERRIDE of the lane's conditional-trigger recommendation | owner ruling — **RULED** |
| `[OPEN-4]` | **§5.5's asymmetry.** Decide: reading-order **report-only**, or add a third arm — *dots layout JSON scored WITHOUT the reordering pass*, or *Qwen output passed THROUGH a layout-free order* — so the bar compares models rather than comparing "has a reordering pass" with "has none". **RULED session 93 (D-IMPL-295): D-O-2 = (1) REPORT-ONLY, no third control arm** — option (2) is recorded as the named route back to a gated reading | owner ruling, at the pre-execution review — **RULED** |
| `[OPEN-5]` | **Build arm B's reference population** (§6): sub-page figure boxes on real scanned pages, page-exact. Candidate mechanism named; not built. Until it exists arm B has no denominator | controller |
| `[OPEN-6]` | Decide whether §5.3's claim leg runs **in-window** (model time on the extract engines) or as an **offline re-score** in the following session, and pre-register `PENDING-CLAIM-LEG` as the verdict in the second case. **RULED session 93 (D-IMPL-295): D-O-3 = (1) IN-WINDOW** — the leg runs at W8-4 step 3 with the extract engines served beside the OCR arms, transport failures CENSUSED OUT of the reading, and **no `PENDING-CLAIM-LEG` deferral is pre-registered**. It is a QUALITY measurement. ⚠ an owner OVERRIDE of the lane's offline re-score recommendation | owner ruling — **RULED** |
| `[OPEN-7]` | Pin the **scorer commit** and re-verify all four pack shas at the pin. A pack sha re-verified at the pin is the pin; a sha copied from this draft is not | controller |
| `[OPEN-8]` | State the **figure-page fraction** of each pack (§5.6 (c)) — the hybrid's throughput claim is a mix property and is uninterpretable without it | controller |

### 9b. Rev 2 — where each OPEN item now stands

| # | Rev 2 disposition |
|---|---|
| `[OPEN-0]` | **OPEN — OWNER, at the W8-4 step-1 serve.** Written as acceptance rows **A3 / A4 / A6** (§4b). Not closed by Rev 2 |
| `[OPEN-1]` | **CLOSED as a fact, by citation:** `km-ocr-dots` is the **ELEVENTH gateway ROUTE** (already routed) and would be the **ELEVENTH stable NAME** — CLAUDE.md says **ten** and the tenth is `km-adjudication` (§4b). The records EDIT itself is A8, at the serve |
| `[OPEN-2]` | **CLOSED on the incumbent side** by `scripts/oi11/incumbent_ceilings.py` (§5, `ceilings/`). **The dots side is impossible before Swap 2** and stays open to the W8-4 step-2b pilot. Three bars' (c) do not land and are report-only: §5.3, §5.5, §5.6 |
| `[OPEN-3]` | **RULED session 93 (D-IMPL-295): D-O-1 = (1) NO NEW SOAK** (⚠ owner override; the OI-289 per-serve precondition is WAIVED for this serve — §4). Rev-2 text kept: **OPEN — owner ruling.** ⚠ Rev 2 adds two facts the ruling needs: `km-ocr-dots` has **never been served on this host** (zero rows in 40 days of gateway ledger, §4b), and OI-382's row records that **the per-serve soak precondition (OI-289) rides the serve step** |
| `[OPEN-4]` | **RULED session 93 (D-IMPL-295): D-O-2 = (1) report-only, no third control arm** — option (2) is the named route back to gated (§5.5). Rev-2 text kept: **OPEN — owner ruling.** Rev 2 makes it non-blocking: §5.5 is report-only **by construction** either way (the incumbent has no block structure to order), so the ruling decides only whether a third control arm is BUILT |
| `[OPEN-5]` | **ANSWERED (§6b): the reference population exists — 622 pack-restricted pages carry a genuinely sub-page figure**, page-exact by construction, under a rule pre-registered before the census ran. Arm B has a denominator. The pack is frozen at the pin |
| `[OPEN-6]` | **RULED session 93 (D-IMPL-295): D-O-3 = (1) IN-WINDOW** at W8-4 step 3, transport failures censused out, no `PENDING-CLAIM-LEG` (⚠ owner override; §5.3). Rev-2 text kept: **OPEN — owner ruling**, and Rev 2 sharpens it: the claim leg's CEILING is now readable offline from P1's frozen `c3_claim_differential`, but the **arm-side** reading still needs the production extractor over each arm's canon. `[OPEN-9]` and `[OPEN-6]` are ruled together |
| `[OPEN-7]` | **Shas re-verified 2026-09-17 — all five MATCH** (§3b), and the "four shas" count is replaced by one row per artefact. The scorer commit and the re-verification **at the pin** remain the controller's, at W8-4 step 2b |
| `[OPEN-8]` | **CLOSED with a measured answer: P2 = 0/58, P3 = 0/120** figure pages — both are ZERO-re-route packs — and **P1 is UNKNOWN from committed files** (host-local only). §5.6 |
| **`[OPEN-9]` (NEW)** | **RULED session 93 (D-IMPL-295): D-O-4 = (4)+(1) with (3) the pre-registered fallback** — P1's frozen `c3_claim_differential` as the reference shape (T2 / DIFFERENTIAL, directional-only), widened with the E5 leg-2 extraction-silver intersection where the packs overlap, paired-agreement diagnostic as the fallback, and the bar RENAMED **claim differential non-regression** (never "recall"; §5.3). Rev-2 text kept: **§5.3 has no fact reference.** P1/P2/P3 carry none; the leg-2 matcher's facts are the E5 real-corpus silver. Options and the lane's recommendation are in the W8-3 lane-O plan §9 (D-O-4). **Owner ruling**, before the pin |
| **`[OPEN-10]` (NEW)** | **RULED session 93 (D-IMPL-295): D-O-5 = (3) BOTH halves, NEVER pooled** — the 14 real table pages (reference: Fable-silver transcripts) AND a scan-sim render of the byte-pinned T4 `c2-duty-matrix-en.pdf` (reference: `generator-manifest.json`'s declared cell structure, never the parsed GFM); the table question is report-only, and the span-preserving writer is the OI-253 / W8-6 build question (§5.8). Rev-2 text kept: **P4's composition** — the 14 real table pages, a scan-sim render of the byte-pinned T4 `c2-duty-matrix-en.pdf`, or both (never pooled). **Owner ruling**, before the pin (lane plan D-O-5) |
| **`[OPEN-11]` (NEW)** | **§5.9(ii) is REFERENCE-BLOCKED**: the Fable silver of both packs is line-free, so line-level recall is unmeasurable at any parameter (§3b, §5.9). OI-258 needs a line-structured reference before it can be scored. **Controller**, and it may end as "not scored in this window" |
| **`[OPEN-12]` (NEW)** | **§5.4's `k` on a zero floor** — the count bound is derived at W8-4 step 2b from the **INCUMBENT's** pilot re-run (`ceil(incumbent_pilot_count × 119 / n_pilot) + 1`, floor 1), never fitted to the candidate, or the runaway class stays report-only (§5.4 (iii)). **Controller, at 2b** |

---

## 10. What this run does NOT decide

* It does **not** re-open the acceptance ledger (closed, D-IMPL-224).
* It does **not** change `km-ocr`'s identity for any other purpose; a FLIP changes one boolean.
* It does **not** touch the strata gates, the OI-52 exemption, or any language's tier.
* It does **not** license enabling `[adjudication]`, the `km-adjudicate.timer`, or any other
  installed-disabled unit.
* **Rev 2 additions:**
  * ⚠ **It does not fix T4 C2.** The 0/24 merged-cell loss is on the **born-digital parse** path
    (`src/km/ingest/parse.py:252` `rows_to_gfm`, no span concept), which `[ocr].hybrid_enabled` does
    not touch; and on the OCR path `html_table_to_gfm` repeats `colspan` and **drops `rowspan`**
    before canon. A span-preserving writer is an OI-253 / W8-6 BUILD question (§5.8 T-c).
  * ⚠ **It does not license BUILDING a new routing rule.** Wave plan §4 W8-4 step 3's "the routing
    rule is built" names a different object from §2a's pre-registered rule; a new rule is a
    behavioural delta needing its own D-IMPL-191 demonstration.
  * It does **not** move `EXTRACTOR_VERSION`, any prompt file, or any strata-gate row.

---

**Rev 2 artefacts (committed with this revision, so a reviewer can re-run rather than trust):**
`scripts/oi11/incumbent_ceilings.py` + `eval/packs/ocr-bakeoff/ceilings/` (the incumbent-side (c),
sha-pinned inputs, offline); `scripts/oi11/census.py` + `eval/packs/ocr-bakeoff/census/`
(table / dense-list / figure censuses, rules pre-registered before they ran);
`eval/reports/session-75/l5/multicol_census.py` (OI-256, re-run at `f5ae1c07`);
tests `tests/unit/eval_tools/test_oi11_incumbent_ceilings.py`,
`tests/unit/eval_tools/test_oi11_census.py`, `tests/unit/eval_tools/test_ab_extract_driver_oi319.py`.
Lane plan and its Fable round-1 review: `docs/plans/wave-8/w8-3/lane-O-plan.md`,
`eval/reports/session-92/w8-3/reviews/lane-O-plan-round1.md`.

**Sources this draft is built on, so a reviewer can check it rather than trust it:**
`docs/plans/open-items.md#oi-11` and `#oi-45`; `docs/plans/deferred-items.md:97,102`;
master plan lines 241/248/289/292/322 and **R3**; **D-IMPL-18** (the Wave-2 bake-off);
**D-IMPL-263** (the two reading-order fixes) and **D-IMPL-262** (the runaway vocabulary);
**D-IMPL-257/259/260/267/269** (A8 figure recovery and the OI-45 rulings);
`eval/packs/model-validator/PREREG-e6.md` §0/§1.3 and `PREREG-e6-1b.md` §4/§5/§9 (the shape, the
soak and the pack-as-object rule); `eval/real/gold/ocr-differential/README.md`;
`eval/silver/ocr-fable-ru/rollup-tier.md`; `eval/silver/ocr-1b-lightmedium/README.md`;
`src/km/ingest/ocr.py:440-467` and `src/km/evalx/ocr_normalize.py:_reading_order`.
