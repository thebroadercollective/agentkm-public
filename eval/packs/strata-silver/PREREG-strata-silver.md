# PREREG — Fable-silver → `km.strata_gates` PROMOTION (OI-192 / D-IMPL-240 A4)

**Status: the RULE IS PINNED (§8) and NOT YET REGISTERED.** This document was written while the
rule was missing, so §1–§7 read as a question put to the owner. The owner answered it at session
78 (2026-09-09, **D-IMPL-273**): shape **(i) MATCHED CONTROL**, whose terms are pinned in the
**NEW §8**. The rule is BUILT as the module constant
`km.claims.silver_promote.MATCHED_CONTROL_V1`; `RULES` is still **empty**, so every promotion
still refuses at refusal 4 and that refusal is still the default path (§5). Registration is ONE
line and lands at the E-final pre-registration, once the stratified pack exists (OI-298).

Written: session 74, 2026-09-07. Landed with migration `0041_strata_gates_margin_trust.sql`.
§8 added session 78, 2026-09-09, with migration `0044_strata_gates_margin_silver_exempt.sql`.

---

## 1. What is ruled, and what is not

Ruled (owner, session 67, 2026-09-04; `docs/plans/evolution-2/e-smoke-sitting.md` §A4,
D-IMPL-240 row A4):

- a Fable-silver real-corpus reading **MAY** light a cell;
- the **trust label is RECORDED on the row** and **RENDERED by `km status`**;
- a **writer exists**;
- the promotion carries the **SAME `n >= 150` + pre-registered-rule conditions** D-IMPL-235 sets
  for the demotion instrument;
- R20's exemption-**RELEASE** half (real gold) is **unchanged**;
- D-IMPL-224 stands: Fable-silver is never human truth — the visible trust column is the honesty
  mechanism.

**Not ruled: the RULE itself** — what reading, against what bar, lights a cell. The owner ruled
the *conditions on* the rule, never the rule. §6 puts that decision.

## 2. The instrument

| | |
|---|---|
| metrics | `silver_recall_floor`, `silver_precision` (`km.claims.silver_promote.PROMOTION_METRICS`) |
| matcher | `eval/tools/fable_silver_leg2_pipeline.py::match_rows` — **the** leg-2 deterministic matcher, imported, never re-implemented. The same function the E6 Tier-2 real-corpus leg calls |
| normaliser | `fable_silver_leg2_pipeline._norm` (whitespace-collapsed casefold), substring-either-way tolerance on both value and entity |
| candidate scope | same `chunk_id` only — never corpus-wide |
| scored labels | `kind == "fact"` only (`silver_strata_score.SCORED_KIND`). The pack also carries `relation` and `tension_candidate` labels the extractor was never asked to emit; scoring against all 1,488 gives 0.4724, against the 1,368 `fact` labels 0.4993 — the figure session 60 reported |
| recall denominator | silver `fact` labels of the cell |
| precision denominator | DEDUPED pipeline claim sightings on the cell's chunks, keyed `(chunk_id, norm(entity), norm(value))` — 4,673 rows → 3,357 sightings on the E5 pack. Undeduped, precision is a function of the chunker |
| power condition | `n_silver >= 150` **and** `n_claims >= 150`, per cell. `silver_promote.MIN_CELL_N == lang_spot_check.MIN_CELL_N == 150`, pinned by a test |
| run id | `silver-real:<pack sha[:12]>:<YYYY-MM-DD>:<extractor version>:<rule id>` — the extractor version is a colon-delimited field so `km.claims.strata`'s staleness filter recognises it |
| trust label written | `fable-silver-real` |
| audit row | one `strata_gates.silver_promote` per promotion, in the same transaction as the rows and their sweeps |

## 3. Ceiling / floor, computed from the frozen pack (construct validity (c))

Computed by `eval/tools/silver_strata_score.py score` on `eval/silver/fable-real`
(`silver-final.jsonl`, 1,488 labels / 1,368 `fact`), recorded in
`eval/reports/session-74/a4-trust-silver/{scores.json,silver-strata-demo.md}`. **Overall
deterministic floor recall 0.4993.**

| cell | n_silver | recall floor | n_claims | precision | powered? |
|---|---:|---:|---:|---:|---|
| html/en | 298 | 0.5537 | 763 | 0.3735 | yes — but EXEMPT, refused |
| html/ru | 287 | 0.5296 | 809 | 0.3436 | yes — but EXEMPT, refused |
| standard/en | 163 | 0.4908 | 239 | 0.4268 | **yes — the ONLY eligible cell** |
| standard/ru | 144 | 0.2708 | 377 | 0.1963 | no |
| techdoc/en | 135 | 0.5037 | 419 | 0.2649 | no |
| textbook/en | 75 | 0.4800 | 143 | 0.3986 | no |
| other/en | 73 | 0.4658 | 198 | 0.2677 | no |
| paper/en | 58 | 0.5862 | 172 | 0.4186 | no |
| html/und, html/mixed, standard/{und,mixed}, textbook/und | 2–51 | — | 8–118 | — | no |

> ⚠ **2026-09-09, D-IMPL-273 — corrected BY CITATION, not by rewriting.** Refusal 2 is **LIFTED**
> and the `html/en` and `html/ru` cells above are **PROMOTABLE**; the "powered?" column's
> `EXEMPT, refused` gloss and consequence 2's "the writer must refuse (§4, refusal 2)" read the
> **pre-ruling** rule. The MEASUREMENTS are unchanged and stay byte-identical — this is a record
> of what was measured under the rules of the day, and rewriting a frozen measurement table to
> match a later ruling is exactly what the no-edit clause exists to prevent (the same
> correct-by-citation discipline the Design baseline uses). **The ruled reading of this same
> table is §8's Finding 1**, where those two cells LIGHT and `standard/en` — the cell this table
> calls "the ONLY eligible" one — is REFUSED for want of a control.

**Two consequences, both owner-facing:**

1. **No floor anywhere near `[gates].extraction_f1_min = 0.75` is reachable on this
   instrument.** The deterministic floor tops out at 0.586 per cell and 0.499 overall; the
   adjudicated *semantic* ceiling from E5 was ≈0.71 with half-samples reading 0.51 and 0.35.
2. **Run against today's evidence the writer would light AT MOST ONE cell** (`standard/en`).
   The two cells with a comfortable `n` are html, which the writer must refuse (§4, refusal 2).
   E-final has to draw a **bigger, cell-stratified** silver pack — E5's was 21 documents / 197
   chunks drawn for coverage, not for per-cell power — or it lights nothing.

## 4. Construct validity (a)–(d), for the criterion this instrument would carry

**(a) What property of the measured thing moves it.** Genuine extraction quality on real
documents: whether the extractor emits, for a chunk, a claim whose entity and value agree with a
Fable-silver fact from the same chunk.

**(b) What else moves it — a long list, which is the problem.** The matcher's leniency
(substring-either-way); claim VOLUME (precision is matched/emitted, so an arm that emits fewer,
safer claims scores higher precision and lower recall — 1,033 vs 709 claims across the two E6
arms); the sighting dedupe policy (4,673 → 3,357 on the same 197 chunks); chunking (the OI-253
table-structure family swallows values into blob claims, which read as misses); the silver
pack's own composition (37 of 197 chunks are labelable-empty furniture); the label KIND mix
(§2); and the silver's own error rate — it is Fable-silver, never human truth (D-IMPL-224).

**(c) Ceiling/floor under real emissions, computed from frozen logs by a committed script.**
§3, computed by `eval/tools/silver_strata_score.py` (committed) over frozen files, not assumed.

**(d) Does it separate a known-better from a known-worse case? — NO, not consistently.** On the
only real pair the project has (E6 round-1b incumbent vs candidate, same pack, same matcher,
frozen `realcorpus.json`) the candidate wins `standard/en` by +0.19 and loses `html/en` by
−0.09; 3 cells better, 7 worse, overall 0.3056 vs 0.2822 — and the owner ruled the pair
"roughly a wash" (D-IMPL-251). The table is in
`eval/reports/session-74/a4-trust-silver/silver-strata-demo.md` §b3.

**Therefore, by the owner's own construct-validity rule (D-IMPL-246):** an **absolute-floor**
promotion rule on the deterministic matcher fails (c) and (d) and would have to be
**report-only**. That is why no rule is registered here.

## 5. What is enforced TODAY (the mechanism, pre-registered)

**TEN** refusals in `km.claims.silver_promote.write_silver_gate_rows`, each with a test.
(Refusal 2 was STRUCK by D-IMPL-273; its NUMBER is left standing rather than renumbering nine
refusals that this document, the tests and the addendum all cite by number.)

1. **under-powered cell → NO ROW.** Deliberately ASYMMETRIC with the demotion instrument, which
   writes *passing* rows for an under-powered cell because passing is its do-nothing direction.
   Here **passing is the act**, so the fail-safe default is no row.
2. ~~**`html`/`other` refused**~~ — **STRUCK 2026-09-09 by owner ruling D-IMPL-273 term (i).** An
   html/other promotion IS written, and it is **never a release**: only `human-gold` releases the
   OI-52 exemption (`km.claims.strata_trust.RELEASES_OI52_EXEMPTION`, UNCHANGED), and
   `km.claims.strata_exemption.EXEMPT_GATE_ROWS_SQL` now counts supersession **by `trust`**
   rather than by metric shape. What replaced this refusal is a RELEASE guard, not a WRITE
   guard, and the exemption becomes the **absent-row default PER CELL**: LIT → canonical,
   FAILED → degrades like any claim-eligible stratum, NO row → exempt until the date. Full terms
   in §8.
3. **stale `eval_run_id` refused** — the id must carry the live `EXTRACTOR_VERSION`.
4. **unknown/blank `rule_id` refused** — `RULES` is a closed dict in CODE, never a `km.toml`
   key (a `km.config`-backed bar is a bar an admin can move after seeing the numbers). **This is
   the refusal every promotion hits today.**
5. **unknown metric refused.**
6. **pack sha mismatch refused** — and the sha is recorded in `evidence`.
7. **monotone trust** — an upsert may not lower a cell's recorded trust
   (`km.claims.spot_check.upsert_gate_row`).
8. **no bar, no reading** (added in the round-2 fold of the L1 review, finding F1) — a row with
   no `measured` (or a NaN/infinite one — round-3 fold, F10: NaN is "no measurement" wearing a
   number, and an infinite reading clears every bar), or a rule whose
   `threshold_for` yields no bar, is refused, and the DDL says so
   too: `strata_gates_silver_needs_bar` in migration 0041 refuses `silver\_%` rows carrying a
   NULL `measured`/`threshold`. This is the refusal the margin guard rests on: `marginal` is
   GENERATED under `threshold IS NOT NULL`, so a bar-less passing row would read **lit** and
   never meet the guard at all.
9. **both promotion metrics, or neither** (added 2026-09-09, D-IMPL-273; closes the L1 review's
   F13). A batch in which any target cell does not carry a row for EVERY member of
   `PROMOTION_METRICS` is refused. D-IMPL-235's demotion rule R-2 is explicitly both-metrics and
   the ruling says "the SAME conditions"; without it `cell_state` — `bool_or(NOT passing OR
   marginal)` over the rows that EXIST — lights a cell off a single passing row.
10. **a `und`/`mixed` TARGET is refused** — frame-only labels (an abstention and an en/ru
    rollup) that no tier places and for which no first-class control "of the same language
    family" exists. Fail-safe: such cells are advisory in claim-eligible types today and stay
    advisory. A **FIRST-CLASS** target is NOT refused (ruling O1 = PERMISSIVE).
11. **a FAILING row whose control pool is too thin** — power condition **P1**: a row with
    `passing == False` and `control_pool_n < 3` is refused, ABSENT counts as ZERO, and it fires
    AFTER the verdict is derived because only the writer may decide what fails. A PASSING row
    writes from any pool size. See §8.

**And the verdict is DERIVED, not accepted.** The bar for a row comes from the RULE —
`PromotionRule.threshold_for(row)`, which fits both shapes in §6 (an absolute floor, or a
matched control reading the row's own `control`) — and `passing` is then
`float32(measured) >= float32(threshold)`. A caller that sends `threshold`/`passing` has them
CHECKED against the rule and is refused on disagreement, never silently overwritten. This is
what makes "passing is the act" a mechanism rather than a sentence: the harness computes
`passing = True` for every powered cell, and nothing outside `km.claims` decides what passes.

**What the harness sends, and what the operator sees** (round-3 fold, F9/F12). The writer
refuses a *batch*, so `eval/tools/silver_strata_score.py write-gates` sends only the cells the
writer can accept — `assemble_promotion_rows` skips exempt (`html`/`other`), under-powered
(either denominator `< 150`) and unmeasured cells and **prints each one with its reason** before
the write; 0 eligible cells is exit 2 before any database contact. The filter mirrors the
refusals one for one and adds no policy of its own: a careless caller still hits the writer.
After the write the command prints the per-row verdict **read back from `km.strata_gates`** —
`measured / bar / PASS | PASS(marg) | FAIL` — because the bar is the rule's, `passing` is derived
inside the writer and `marginal` is a generated column, so anything printed from the harness's
own inputs would be a guess about the write rather than a report of it.

Plus one mechanism that is not a refusal: **both promotion metrics are GUARDED by the OI-182
margin (0.01)**, so a hairline silver pass is recorded `lit-marginal` and does **not** light the
cell. This is deliberate while the rule is unpinned: "passing is the act", and a pass by less
than the noise must not be the act. **If the owner picks a matched-control rule carrying its own
δ (as the demotion instrument's 0.10 does), that δ is the margin and a later migration (0044)
moves `silver_recall_floor`/`silver_precision` from `MARGIN_GUARDED_METRICS` to
`MARGIN_EXEMPT_METRICS`.** ⚠ **This pre-commitment FIRED on 2026-09-09** (ruling O4, D-IMPL-273):
shape (i) carries δ = 0.10, and `migrations/0044_strata_gates_margin_silver_exempt.sql` made the
move. The number in the parenthetical was corrected 0042 → 0044 at the same time (0042 is
`claims_value_raw_extractor`, 0043 is OI-323's `chunks.graphic_dropped`). **From 0044 on,
δ = 0.10 is the ONLY margin behind a silver row**, and §8 records that it is a TRANSFERRED
convention rather than a measured floor.

## 6. The decision this document is waiting for (owner)

> **ANSWERED 2026-09-09 by owner ruling D-IMPL-273: shape (i), the MATCHED CONTROL. The terms
> are §8**, which also records the five sub-rulings (O1–O5) and ruling 8's median fallback. This
> section is kept as the record of the question and of the two shapes that were weighed; §6 is
> editable (the no-edit clause below covers §2–§5 only), and the erratum beneath it still
> governs the "no other file changes" sentence.

**Which rule decides a promotion?** Two survivable shapes; an absolute floor is not one (§4).

- **(i) A matched control**, exactly as the demotion instrument does it (`lang_spot_check` bars
  each cell against a matched EN control, `threshold = control − δ`, precisely because that
  cancels matcher bias). Promotion analogue: light a cell iff its reading is not more than δ
  below the best measured first-class cell of the same source type (or the corpus-wide
  first-class median), with `n >= 150` on both denominators. *Inherits the demotion
  instrument's construct argument wholesale — which is the most plausible reading of "the SAME
  conditions". Weakness to state plainly: it lights cells RELATIVE to a corpus whose absolute
  quality is unmeasured.*
- **(ii) An adjudicated semantic recall bar** — the ≈0.71 number, which needs a Fable
  adjudication pass over the unmatched set. To reach `n >= 150` **per cell** (not 150 total, as
  E5 did) this costs ~150 adjudications × the number of candidate cells. *Strongest construct,
  biggest bill.*

**How the answer lands in code.** Whichever shape the owner picks becomes one entry in
`km.claims.silver_promote.RULES`: `PromotionRule(rule_id=…, prereg="eval/packs/strata-silver/
PREREG-strata-silver.md", describe=…, threshold_for=<the bar for one row>)`. Shape (i) reads the
row's matched control (`threshold_for=lambda row: row["control"] - 0.10`); shape (ii) is a
constant (`lambda row: 0.71`). No other file changes — in particular the scorer does not gain a
bar, because a bar the harness computes is a bar the harness can recompute.

> ⚠ **ERRATUM 2026-09-07 (session 75, recorded under D-IMPL-258 ruling 3; §6 is editable — the no-edit
> clause below covers §2–§5 only).** The sentence "No other file changes" is **WRONG for shape (i)** and
> true only for shape (ii). Shape (i) is written `threshold_for=lambda row: row["control"] - 0.10`, but
> `eval/tools/silver_strata_score.py::assemble_promotion_rows` emits **no `control` value** on the rows it
> hands the writer (the row dict carries `source_type`, `language`, `stage`, `metric`, `measured`,
> `n_silver`, `n_claims`, `chunks` — and deliberately no `threshold`/`passing`), so shape (i) as drafted
> would raise on the first row. **The SCORER must compute a per-cell matched control before shape (i) can
> be pinned** — that is a code change, and it is a precondition on OI-192's `deferred-items.md` trigger row
> alongside L1 F13/F14/F15 and OI-298. Nothing else in this section changes; the owner's ruling was (iii)
> pin nothing now, with a stated lean to (i).

**No-edit clause.** Once a rule is registered in `RULES` and this document names it, §2–§5 of
this file are frozen for that rule: changing the matcher, the denominators, the power condition
or the margin treatment requires a NEW rule id and a new section here. Editing a pinned rule's
terms after seeing a reading is the failure this document exists to prevent.

> **How D-IMPL-273's corrections fit the clause.** §2–§5 are not frozen YET — no rule is
> registered — but they freeze the moment `silver-matched-control-v1` is registered. So the
> corrections that ruling needed were made **before** that commit, and this is the COMPLETE list
> the freeze audit at registration must match: (i) §5's refusal list becomes TEN, (ii) refusal
> 2's paragraph is struck and replaced by the supersession-by-trust rule, (iii) §5's margin
> parenthetical becomes "(0044)", (iv) **§3's line naming refusal 2 is corrected BY CITATION** —
> a dated note beneath a byte-identical measurement table, never a rewrite — and (v) §5's margin
> paragraph gained the dated "⚠ This pre-commitment FIRED" sentence, recording that the O4 move
> actually happened. (v) is a statement about the pre-commitment's own OUTCOME rather than a
> change to its terms; it is enumerated here because a freeze audit that finds an unlisted edit
> cannot tell the two apart (code review m4). The rule's own terms went into the **new §8**
> rather than into §2–§5, because a new section is not an edit to a frozen one and it keeps the
> frozen terms and the pinned rule visibly separate.

## 7. Provenance of every number above

| number | source |
|---|---|
| the per-cell table (§3) | `eval/reports/session-74/a4-trust-silver/scores.json`, produced by `eval/tools/silver_strata_score.py score --pack eval/silver/fable-real` |
| 0.4993 / 49.8% | this run; `eval/reports/session-60/legs23/leg2-fable-silver.md` |
| the E6 arm comparison (§4d) | `eval/reports/session-72/e6/w1b-ingestion/{incumbent,qwen38-27b}/tier2/realcorpus.json` (frozen, pinned by `e6-pin-w1b-ingestion`) |
| ≈0.71 adjudicated semantic ceiling | `eval/reports/session-60/legs23/leg2-fable-silver.md` |
| "roughly a wash" | D-IMPL-251 (owner, session 73) |
| §8's Finding 1, and all five variants | `eval/reports/session-78/oi-192/control-probe.{json,md}`, produced by `eval/tools/silver_control_probe.py --scores <scores.json>` over the same frozen pack |

## 8. THE PINNED RULE — `silver-matched-control-v1` (D-IMPL-273)

**Added 2026-09-09.** A NEW section, not an edit to a frozen one. Plan of record:
`docs/plans/evolution-2/oi-192-matched-control-plan.md` (Rev 4).

### 8.1 The ruling, verbatim

> The OI-192 / A4 Fable-silver promotion rule is **shape (i) MATCHED CONTROL** from §6: *a
> supported-language cell lights iff its Fable-silver reading is not more than δ = 0.10 below the
> CONTROL, with n ≥ 150 on both denominators; CONTROL = the best measured FIRST-CLASS cell of the
> same `source_type`, falling back to the corpus-wide first-class median when no first-class cell
> of that `source_type` reaches n ≥ 150.*
>
> — owner, session 78, 2026-09-09, recorded as D-IMPL-273.

**Ruling 8, the MEDIAN FALLBACK (same sitting).** When the same-`source_type` first-class pool
holds fewer than **two** other powered cells, the control is the **corpus-wide first-class median
over the CLAIM-ELIGIBLE source types** (`html`/`other` excluded from the pool); an `html`/`other`
cell FAILS only if **more than 0.10 below that median**; **bar 2's (d) is marked WEAK** and **the
margin is reported per row**. A proposed matched-pool *guard* — suppress the comparison rather
than the write — was **REJECTED**.

**The five sub-rulings.** **O1** — a FIRST-CLASS cell IS a promotion target (PERMISSIVE); the
instrument's present-day job is upgrading claim-eligible en/ru cells from `T1-transferred` to
`fable-silver-real`. `und`/`mixed` stay refused. **O2** — the median fallback pool EXCLUDES
`html`/`other`. **O3** — "the best" is ONE winning control cell, read on both metrics. **O4** —
the promotion metrics LEAVE the OI-182 margin guard, migration **0044**. **O5** — build now,
REGISTER at the E-final sitting in a separate pre-registered commit.

**The OI-52 per-cell terms** (part of the same ruling): (i) the writer MAY write
`fable-silver-real` rows on `html`/`other` targets; (ii) such a row is NEVER a release — only
`human-gold` releases the exemption, so `EXEMPT_GATE_ROWS_SQL` and the registry's reversal
trigger stopped counting `fable-silver-real` rows as supersession; (iii) eligibility consults
`html`/`other` **cell by cell** — LIT → canonical, FAILED → degrades like any claim-eligible
stratum, NO row → exempt until the date; (iv) the expiry is renewed for the still-unmeasured
cells at E-final's close. ⚠ **The renewal date (2027-02-05) is PROPOSED, not owner-named**, and
the renewal is NOT executed by this lane.

**The ordering question (R3) is RULED — owner ruling 15, 2026-09-09.** Term (iv) STANDS: the
renewal lands at E-final's close, *with a pre-registered FALLBACK DATE of* **2026-10-22**. If
E-final's close has not been reached by that date, `docs/plans/evolution-2-plan.md`'s hard-date
branch (b) fires — the renewal re-measurement is taken on the then-current substrate BEFORE the
2026-11-05 expiry, naming which measurement satisfies the clause, and the E-final readings then
*confirm* rather than *constitute* the renewal. 2026-10-22 sits inside the existing
`EXEMPTION_RENEWAL_LEAD_DAYS = 30` warning window, so the operator has already been told by the
time the decision point arrives. Neither ruling is overridden and the two documents say the same
thing. **This lane does not move `EXEMPTION_EXPIRES` or `registry.py`'s twin** — the module's own
docstring forbids moving the date without re-measuring, and
`test_evidence_file_agrees_with_the_declared_expiry_and_scope` is the mechanism that enforces it.

### 8.2 The control algorithm, pinned

Computed by `eval/tools/silver_strata_score.py::resolve_controls` over ONE `scores.json` — one
pack, one matcher, one extractor, never across packs.

**Powered** = `n_silver >= 150 AND n_claims >= 150`, both metrics present and finite. The SAME
predicate governs TARGET and CONTROL. ⚠ **Recorded divergence from the demotion twin:**
`lang_spot_check` powers the TARGET only — its control is a drawn parity sample with no `n`
condition. This build reads "n ≥ 150 on both denominators" as a condition on BOTH SIDES, on the
ground that a bar computed from an unmeasurable control is exactly the un-auditable number the
power condition exists to forbid. That is a READING, recorded as one.

**Matched pool** for target `T = (st, lang)`: every `C = (st, L)` with the same `source_type`,
`L` first-class, `C != T`, `C` powered.

**Branch A — matched control** (`control_branch = "A-matched"`), taken when `T` is claim-eligible
and the matched pool is non-empty, **or** when `T` is `html`/`other` and the matched pool holds
**≥ 2** members. Control = the **"best"** cell: rank by `silver_recall_floor` DESC, tie-break
`silver_precision` DESC, tie-break `language` ASC. ONE cell wins and BOTH of its metrics are
read. The ordering is TOTAL, so a tie never depends on `dict` order. "Best" makes the bar the
HARDEST available, which errs conservative where *passing is the act*, and gives one auditable
provenance per row — the demotion twin's shape.

**Branch B — the ruled MEDIAN**, taken when `T` is `html`/`other` and the matched pool holds
**< 2** members (**ruling 8**, `control_branch = "B-median-thin-pool"`), or when any target's
matched pool is **empty** (`"B-median-empty-matched"`). Pool = every powered first-class cell of
a NON-exempt `source_type`, self-excluded. Control = `statistics.median` of that pool, **computed
independently PER METRIC**; `control_cell` is null.

* **Branch precedence:** an html target with ZERO powered siblings satisfies both conditions.
  **`thin-pool` WINS** — it is ruling 8's own name for the switch and the empty case is its limit.
* **Even-pool rule, pinned:** the median of an even pool is the MEAN of the two middle readings —
  **a number no cell produced**. Accepted deliberately (the ruling says *median*), and
  `control_pool`'s member READINGS are what make it re-derivable. *Rejected alternative:*
  `statistics.median_low`, which always returns a real member reading and would let
  `control_cell` be named — rejected because the low median is a different and strictly harsher
  statistic per metric, and the two metrics' low-medians can come from different cells, which is
  the two-provenance shape O3 already refused.

**Self-exclusion (`C != T`) is load-bearing, not hygiene.** Without it a first-class target is
its own control and `measured − control ≡ 0`, so the bar cannot be failed by construction. §8.5
measures it: `standard/en` reads d = **+0.0000** on BOTH metrics self-inclusive. Under O1 =
PERMISSIVE this is the common case, not a corner one.

**The STEP ORDER is pinned**, because getting it wrong is a crash rather than a refusal:
(a) resolve the BRANCH first, from the target's source type and matched-pool SIZE; (b) build the
SELECTED branch's pool; (c) **if that pool is empty → refuse `no-control` and RETURN, before any
statistic is computed.** `statistics.median` is never called on an empty list, by control flow
rather than by exception handling. The reachable case is one label short of real: `standard/en`
at `n_silver` 163 → 149 empties the median pool while both html cells keep their single sibling.
**And the single html sibling is NEVER used as a fallback control** once branch B is selected —
ruling 8 sent the target to the median.

**The POOL-SIZE-2 DISCONTINUITY, recorded (P3).** For an `html`/`other` target the bar switches
POPULATION — from *another html cell* to *the claim-eligible median* — on whether a **second**
other html cell happened to be powered by the draw. Two draws differing by one powered cell
therefore compare the same target against two different populations. This is a property of the
ruled design, not a defect engineered away here; it is why `control_source`, `control_branch`,
`control_pool` and `control_pool_n` ride on every row.

**Exempt source types are TARGETS but never MEDIAN controls** (O2). The matched branch can never
hand an exempt control to a non-exempt target (same `source_type` by construction), so the median
is the only route by which html readings could set a claim-eligible cell's bar — and html is a
different population; the exemption exists because it is. ⚠ **Ruling 8 turns that argument on its
head for html TARGETS**, which are barred against exactly the population O2's rationale calls
different. Recorded, not hidden: it is the owner's trade, taken knowingly, because the rejected
guard preserved like-for-like comparison at the cost of having no failing direction at all on any
realistic pack.

**The bar:** `threshold = control − 0.10`, per metric, computed by
`km.claims.silver_promote.matched_control_bar`; `passing = float32(measured) >= float32(threshold)`,
DERIVED in the writer. A row with no usable control is REFUSED at three layers (§5 refusal 8, the
rule's `None`, and the `strata_gates_silver_needs_bar` DDL CHECK) and **there is no fallback
absolute floor anywhere in the build** — §4 records that an absolute floor on this instrument
fails construct validity, and re-introducing one as a silent default would be that failed
criterion wearing the matched control's name.

**Not adopted: a coupled AND-verdict.** The demotion instrument fails a cell only when BOTH
metrics fail. `PromotionRule.threshold_for` is per-ROW and cannot express a cross-metric coupling,
so under refusal 9 the promotion is **stricter** than its twin: a cell lights only when both
metrics clear their own bar, and one failing metric writes a FAILING row that degrades the cell.
On an instrument where passing is the act, stricter is the fail-safe direction. **Recorded, not
hidden** — it is the one place this instrument does not mirror the demotion construct, and under
the per-cell extension the asymmetry now reaches `html`/`other`.

### 8.3 P1–P6 — the power conditions inside the ruled branch

Attributed **"controller, on Fable review round 1, for owner read at the pre-registration"**.
These are POWER CONDITIONS INSIDE the ruled median branch — **not** the rejected guard, which
suppressed the COMPARISON; these suppress only the WRITE of a degrade.

| # | term |
|---|---|
| **P1** | a **FAILING** row is WRITTEN only when its control pool holds enough powered cells; below that the **FAIL direction is REPORT-ONLY** (LIT rows still write — they change no claim state). Scope: **EVERY target, both branches**. `control_pool_n` is whichever pool produced the bar. ABSENT `control_pool_n` counts as ZERO and an absent `control_branch` takes the STRICTER term. Writer twin = refusal 11; harness skip reason = `fail-report-only`. **The threshold is PER BRANCH — see §8.3a, owner ruling 16** (P1 was first adopted as a flat ≥ 3 on both branches; ruling 16 replaced that) |
| **P2** | `evidence.control_pool` carries the **member cells with their readings**, plus the **per-row margin** (`measured − bar`) |
| **P3** | the branch rule is **scoped to `html`/`other`**, with the **pool-size switch recorded** as a known discontinuity |
| **P4** | the **precision-density confound is named**; a **precision-only FAIL** is read against the recall reading **and** the E6-arm separation reading **BEFORE** the queued degrading sweep is drained |
| **P5** | failure geometry **re-measured and pre-registered** on the E-final corpus — BOTH geometries: the html/other one and the claim-eligible one a `T1-transferred` restore would expose |
| **P6** | the **staleness seam** (§8.4) and the **three-stage cascade** (`advisory_sweep` → `contradict` → `regen_pages`) are in the leg |

### 8.3a P1's FAIL-write power term is PER BRANCH — owner ruling 16 (2026-09-09)

**The terms, pinned:**

```
km.claims.silver_promote.MIN_CONTROL_POOL_FOR_FAIL_MATCHED = 2
km.claims.silver_promote.MIN_CONTROL_POOL_FOR_FAIL_MEDIAN  = 3
```

read per row from `control_branch` by `km.claims.silver_promote.min_control_pool_for_fail`, in
BOTH the writer's refusal 11 and the harness's `fail-report-only` skip. An absent or
unrecognised branch takes the STRICTER of the two, the same fail-safe reading as an absent
`control_pool_n` counting as zero.

**Why they differ.** The two branches are not the same instrument and their pools have different
CEILINGS. With `[languages].first_class = {en, ru}` a MATCHED pool is *"same `source_type`,
first-class, not the target"*, so it tops out at **1** for a first-class target and **2** for a
supported-language one. Under P1's original flat ≥ 3, therefore, **branch A could never write a
FAIL at all** — a cell whose like-for-like control is powered could only LIGHT or be
report-only — and the ruled design would have degraded cells *only* through the median branch,
i.e. **only where its control is weakest**, against the cross-population bar §8.6 marks WEAK.
The matched branch's control is like-for-like (same pack, same `source_type`, first-class), so it
needs less power to be auditable, not more.

**The two consequences, verbatim, each with a test:**

* **(a)** a **SUPPORTED-language** target (e.g. `html/de`) on the matched branch may FAIL **only
  when its matched pool holds ≥ 2 powered same-type first-class cells** (`html/en` **AND**
  `html/ru`) **and it reads more than 0.10 below the BEST of them** — the existing
  one-winning-cell rule (O3, §8.2) is unchanged.
* **(b)** a **FIRST-CLASS `en`/`ru`** target's matched pool is **at most 1**, so it **never fails
  on the matched branch** — report-only, always. Such a cell can still be degraded by silver, but
  only down the MEDIAN branch (term 3), which is what makes §8.4's T1-lit geometry reachable.

**(c)** the median branch is **unchanged at 3**.

⚠ **What this means for the E-final draw and for ruling 9's label budget.** The pre-registration
must state, per funded cell, WHICH BRANCH it will take and hence whether a FAIL is writable at
all. Note the corollary: funding both `en` and `ru` of a claim-eligible `source_type` makes each
the other's matched control — a pool of one for each — and thereby makes **both un-failable on
branch A**, while funding ONE language per type sends each to the median and makes it failable
against the weaker cross-population bar. That is a property of the ruled design, recorded here
rather than engineered away.

### 8.4 The staleness seam — a real hole, RECORDED not fixed

`km.claims.strata._STRATUM_STATE_SQL` applies the extractor-version staleness filter to
`silver\_%` rows, so after a prompt flip a **FAILED** `fable-silver-real` html row reads as
**ABSENT**: the cell silently reverts to exempt and *new* claims are born canonical, while the
already-swept claims keep `'stratum_gate'` and nothing enqueues a recover-direction sweep. The
result is an internally inconsistent cell. This is **pre-existing** behaviour for `spot_check%`
rows and is not introduced by the OI-192 lane — but the lane is what makes it reachable on html.
**The E-final leg's procedure therefore carries: re-run `write-gates` after any prompt flip.**

### 8.5 The offline (c) reading — computed, not assumed

`eval/tools/silver_control_probe.py` (committed) resolves the control under **FIVE** variants
over the frozen E5 pack, with zero database, model or network contact and without registering the
rule. **The fifth variant IS the shipped rule** and CALLS `resolve_controls` rather than
re-implementing it. Output: `eval/reports/session-78/oi-192/control-probe.{json,md}`.

**Finding 1 — the RULED branch.** Each html cell has exactly ONE other powered html sibling, so
`< 2` fires and both go to the median. After O2's exempt exclusion that median pool is
**`{standard/en}` — ONE CELL**, so `statistics.median` returns that cell's reading verbatim:

| target | metric | measured | control | bar | d = meas − ctl | margin | verdict |
|---|---|---:|---:|---:|---:|---:|---|
| html/en | `silver_recall_floor` | 0.5537 | 0.4908 | 0.3908 | **+0.0629** | 0.1629 | **PASS** |
| html/en | `silver_precision` | 0.3735 | 0.4268 | 0.3268 | **−0.0533** | 0.0467 | **PASS** |
| html/ru | `silver_recall_floor` | 0.5296 | 0.4908 | 0.3908 | **+0.0388** | 0.1388 | **PASS** |
| html/ru | `silver_precision` | 0.3436 | 0.4268 | 0.3268 | **−0.0832** | **0.0168** | **PASS** |

Three uncomfortable consequences: **the median pool is ONE CELL**, so "median" here is a single
cell wearing the word; **the smallest margin is 0.0168**, so O4's "0044 changes no verdict" holds
but by an order of magnitude less room and **δ = 0.10 is the decider**; and **the signs FLIP
between metrics** (+recall / −precision), the claim-VOLUME signature — html emits 763 / 809
deduped claims on its chunks against `standard/en`'s 239. `control_pool_n = 1` means P1 would
make any FAIL report-only on this pack; nothing fails, so P1 changes no outcome here.

**Finding 2 — `standard/en` is REFUSED for want of a control.** Its matched pool is empty
(`standard/ru` is under-powered at n_silver 144) and, after O2's exempt exclusion and
self-exclusion, so is its median pool. Skip reason `no-control`; never an absolute floor.

**Finding 3 — self-inclusion is arithmetically un-failable.** Variant 1 reads `standard/en` at
d = **+0.0000** on BOTH metrics. That is what makes self-exclusion a mechanism with a test.

**What CANNOT be computed from frozen material, stated honestly:** any supported-language
(non-first-class) reading — all 13 cells are `en`/`ru`/`und`/`mixed`, so the population the
ruling's word "supported" was about has NO frozen evidence until the E-final draw; any median
pool larger than one, therefore any real test of the ruled branch's own statistic, therefore
P1's ≥ 3 condition in action; `other/*` anything; any post-reset reading (the pack keys on
corpus-A `chunk_id`s, dropped by the 2026-09-08 reset — it is a valid OFFLINE fixture and every
number above is a statement about the INSTRUMENT, never about today's `km`); and a separation
reading.

⚠ **A structural limit found during the build, and it constrains the E-final draw:** a MATCHED
pool of THREE is **unreachable** with `[languages].first_class == {en, ru}` — the pool is "same
`source_type`, first-class, not the target", so its ceiling is TWO. **The matched branch can
therefore never write a FAIL as the project is configured**, and every writable degrade must come
through the median branch.

### 8.6 Construct validity — (d) UNMET for bar 1, WEAK for bar 2

Two gated bars: **bar 1**, the promotion verdict `measured >= control − 0.10`; **bar 2**, the same
verdict acting as a **DEGRADE** on a previously exempt `html`/`other` cell.

**(a)** the DIFFERENCE `measured − control`, on a same-pack / same-matcher / same-extractor
comparison that cancels matcher leniency, dedupe policy, label-kind mix and the silver's own error
rate. **(b)** NOT cancelled, each a live threat: composition mismatch between target and control
(the demotion twin RESAMPLES its control to the target's chunk-kind mix and REFUSES rather than
truncate — **this plan cannot mirror that**, because the control is another cell of a pack already
drawn; the mismatch is EMITTED, not corrected, and this is the one place the promotion construct
is weaker than the demotion construct it inherits from); claim VOLUME; the median pool's
composition, which is a property of the draw; **δ = 0.10 is TRANSFERRED, not measured here** — it
is the demotion instrument's pre-registered tolerance, and D-IMPL-253's warning about the 0.01
margin (*"a pre-registered CONVENTION, not a measured noise floor"*) applies to 0.10 with equal
force, and after 0044 it is the ONLY margin behind a silver row; the ruled branch's control is
CROSS-POPULATION; and **precision is a CLAIM-DENSITY reading as much as a quality reading (P4)**.
**(c)** §8.5. **(d):**

* **Bar 1 — UNMET, and not demonstrable on frozen material.** The project's only
  known-better/known-worse pair is the E6 round-1b incumbent vs candidate, which §4(d) records as
  not separating consistently and which the owner ruled "roughly a wash" (D-IMPL-251). A pair
  ruled a wash can neither demonstrate separation nor refute it.
* **Bar 2 — WEAK, marked so by ruling 8, and the reason is stated in D-IMPL-246's own terms.**
  The comparison is cross-POPULATION and the pool is one cell; the reading moves with the DRAW,
  since which claim-eligible cells are powered is a property of the E-final sample, so the same
  html cell can pass or fail depending on which OTHER source types happened to reach n ≥ 150.
  **Said plainly: bar 2 is pinnable by ruling; it is not a criterion in D-IMPL-246's sense.**

**The honest scope claim, and it is the sentence every readout must carry:** a lit cell means
*"this cell's Fable-silver reading is within 0.10 of a first-class control from the same pack"* —
a **PARITY** claim, not a **QUALITY** claim. It lights cells relative to a corpus whose absolute
quality is unmeasured. It lives in the rule's `describe`, here, in `probes.strata_gates`'s detail
line and in `km strata show`'s footer.

**The rule is pinned by owner ruling, and is recorded as such — NOT as a construct-validity
pass.** P1–P6 are the conditions that keep the ruled design honest, and **the registration must
not land before the E-final stratified pack exists** (OI-298).

### 8.7 Freeze notice

**§2–§5 and §8 are frozen for `silver-matched-control-v1` from the registration commit.** Any
change to the matcher, the denominators, the power condition, the control algorithm, the branch
rule or δ is a **new rule id** (`…-v2`) plus a **new §9**. The id rides inside `eval_run_id`
(`km.claims.silver_promote.silver_run_id`), so a row can always name the rule that decided it.

### 8.8 REGISTRATION — executed 2026-09-10 (session 79, E-final §G.6.2)

**Added 2026-09-10; a NEW subsection, no frozen text edited.** `RULES[MATCHED_CONTROL_V1.rule_id] = MATCHED_CONTROL_V1`
landed in `src/km/claims/silver_promote.py` in its own commit, once the stratified pack existed (OI-298 discharged):
pack `eval/silver/strata-efinal/silver-final.jsonl`, **sha256 `51a067303b669719e70bab2ae749ee6d913affb4e76e4f6e043f186ac82d362d`**
(E-final §G.6.1 draw, seed 78, 8 tranche-1 cells × 32 marker-free chunks = 256 chunks; 2,933 `fact` labels after
generate → blind audit (24/24 canaries caught, 67 real labels flagged) → additions audit (261/276 confirmed)). Scores:
`eval/reports/session-78/e-final/g6/scores.json`. The rule's text, δ, denominators, control algorithm and branch rule
are unchanged from §8.1–§8.3a; this subsection records the act and the pack it was registered against. **Draw predicate as
run (stated per §G.6.1):** `kind IN ('text','table') AND NOT graphic_dropped AND extract_eligible AND language = <cell>` over
documents `status IN ('active','degraded')` of the cell's `source_type` — `extract_eligible` and the status filter are wider than
the bare marker predicate the plan names; both are recorded in `sample-manifest.json.marker_predicate`. Fable review of the
registration commit `6f5e920a`: ACCEPT-WITH-FOLDS (5 MINOR, folded in the follow-up commit).


---

## 9. REPORT-ONLY addition, 2026-09-17 (session 92, W8-3 lane S, OI-346)

**A NEW subsection. No frozen text is edited — §2–§5 and §8 keep their bytes**, which the no-edit
clause requires and `silver_promote.MATCHED_CONTROL_V1` depends on (its terms are pinned verbatim
in §8). Nothing here changes the rule, δ, the denominators, the control algorithm or the branch
rule. **No gate row is written by this lane and no verdict moves.**

### 9.1 What is added

OI-346: *the promotion power condition counts LABELS, not clusters, and every E-final silver
margin sits inside one cluster-bootstrap SE*. Three additions, all **report-only**:

1. **A document-cluster POWER TERM per cell** — `n_documents`, `docs_min_chunks`,
   `docs_max_chunks`, `n_documents_with_silver`, emitted on every scored cell. The ruled
   promotion condition (`n_silver >= 150 AND n_claims >= 150`, §8) is **unchanged**; making it
   stricter would be an owner act, and this lane does not take it.
2. **A per-row cluster-bootstrap CI** for target and control on both metrics: documents resampled
   with replacement, `B = 3000`, `seed = 78`, `cluster = doc_id`, computed from per-document
   `(hit, n)` tallies produced ONCE by the scorer's own matcher (recall and precision are ratios
   of per-document sums, so this is the same statistic, not an approximation — the identity
   resample over the original document multiset reproduces every point reading exactly).
3. **The rule `|margin| < 1 × margin_se ⇒ margin_report_only`**, where `margin_se` is the cluster
   SE of `measured − control` (δ is a constant, so it does not enter the spread), resampling
   target and control jointly, and on the MEDIAN branch resampling every pool member and taking
   the median inside each draw.

`ci`, `margin_se` and `margin_report_only` are emitted on the row and CARRIED into
`km.strata_gates.evidence` through `silver_promote._EVIDENCE_PASSTHROUGH`. **They are never
consulted**: `_decide`, `threshold_for` and every refusal are blind to them, and a metamorphic
test perturbs all three on every cell and asserts the emitted rows (projected free of the three),
the skip table and `_decide`'s output are byte-identical. Attaching gate machinery to a noise
diagnostic is what D-IMPL-278 decision 1 forbids.

### 9.2 Construct validity (a)–(d) for the report-only rule

- **(a) What property of the measured thing moves it.** `margin_se` shrinks as a cell draws more
  INDEPENDENT documents and as their per-document readings agree. The rule fires when the
  extraction difference the margin asserts is smaller than the pack's own sampling noise.
- **(b) What else moves it.** The draw's `doc_cap` and chunks-per-cell, the matcher's tolerance,
  claim VOLUME (precision here is as much a volume reading as a quality one — §4 already says
  so), `B` and the seed (both emitted), and the control BRANCH: a median-branch control's spread
  is the spread of a median over its pool, which is why the pool is resampled rather than treated
  as exact.
- **(c) Its range under the arms' REAL emissions, computed by a committed script.**
  `scripts/oi346/margin_se_census.py` over the three committed frozen packs
  (`strata-efinal`, `strata-tranche2`, `strata-combined-t1t2`):
  **`margin_se` ranges 0.0435–0.1515** and **18 of 48 cell×metric readings (37.5 %) are inside
  one SE**. Output:
  `eval/reports/session-92/w8-3/lane-S/oi346-margin-se-census.{json,md}`. This corroborates
  session 80's ad-hoc reading (per-reading SD 0.056–0.086 recall, 0.051–0.100 precision) with a
  script anyone can re-run.
- **(d) Evidence it separates a known-better from a known-worse case — on REAL cells.** All four
  readings OI-346 names as thin fire: `html/ru` recall +0.0097 (0.15 SE), `standard/ru` precision
  +0.0033 (0.03 SE), `standard/en` recall −0.0165 (0.18 SE), `paper/ru` recall −0.0837 (0.80 SE).
  The widest real margins do **not** fire: `chat/en` precision −0.4796 (6.39 SE), `contract/en`
  −0.4796 (6.43 SE), `email/en` −0.4796 (6.46 SE), and on the combined pack `chat/en` −0.3815
  (8.61 SE). A fabricated 10× margin would separate trivially and is kept only as a unit test.

### 9.3 How a reader must take it

A `margin_report_only` row's verdict is **still the pinned rule's** — the marking says the margin
is inside the pack's noise, not that the row failed. A PASS printed beside a report-only reading
is not a reading (OI-386). Rows written before this lane carry none of the three keys and render
"not recorded"; nothing is back-derived, because the pack is not in hand at read time.
