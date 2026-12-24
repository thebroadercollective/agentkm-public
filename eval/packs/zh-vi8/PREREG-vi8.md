> **AMENDED BY CITATION, session 101 (W8-4 step 5 row E).** The rebuild this
> pre-registration's §8 anticipated was attempted and the builder REFUSED; **VI-8 is
> recorded W8-4-GATED** and the pack in this directory is unchanged (seed 20260918, the
> shas in §4 are live). Two amendments to what is written below:
>
> * **§7(c) is FALSE as written for this pack.** It claims the 8/8/5/4 split "puts the
>   entity-item same-referent prior near 0.5". Item by item, the honest answer to the
>   referent question is "no" on all 8 collision, all 5 designator, all 4 cross-script and
>   ~7 of the 8 same-entity items — a prior near 0.04, at which raw agreement >= 0.90 is
>   reachable by answering "no" to everything and kappa >= 0.80 is unreachable. Any future
>   pack must record its measured same-referent prior HERE and re-derive §7(c) from it.
> * **The same-entity draw rule in §1 ("a term and a longer term CONTAINING it") does not
>   produce same-referent pairs** and is superseded for any rebuild by stated co-reference
>   (a shared Latin gloss, or 又称/简称/…) — which these 23 sources cannot supply 8 of.
>
> Measurements, refusal and set comparisons: `eval/reports/session-101/step5/vi8/`;
> disposition: `eval/reports/session-101/lane-e/report.md`.

# PREREG — VI-8, the Fable-zh adjudication pilot (n = 40)

**Pre-registered 2026-09-18 (session 94, W8-3 lane Z), before any labelling.** The pack is
built and frozen; the gloss lane has run; **no ruling lane has seen an item**, and the owner's
sitting has not been held.

> ⚠ **DO NOT SIT THIS PACK.** The gloss lane found a CONSTRUCT DEFECT in its entity-pair
> strata — 17 of 25 surfaces are sentence fragments, not terms — and the pack must be rebuilt
> before any ruling lane or owner sitting. See `CONSTRUCT-DEFECT.md` beside this file. The
> claim items and every mechanism (the builder's refusal, the collision instrument, the
> sealing, the sitting script, the blinding tests) stand. Registry venue: E9 B4's Appendix-A item 8 (VI-8),
`docs/plans/evolution-2/e9-zh-first-class-plan.md:1100-1146`.

**VI-8 is a DIAGNOSTIC, not a gate** (D-IMPL-278 decision 1). It writes no `km.strata_gates`
row, carries no trust instrument and runs no `--write-gates`. Its verdict is about **whether
Fable-zh labelling may be used as an instrument** — never about zh extraction quality.

---

## 1. Step 1 — item construction and ratios (E9 `:1108-1114`)

40 items: **25 entity-pair** + **15 claim**. The 25 are stratified **8 / 8 / 5 / 4**, and the
builder **REFUSES** rather than shipping a pack that does not fill each stratum exactly (it did
refuse, once — see §6).

| stratum | n | draw rule |
|---|---|---|
| `entity_same` | 8 | a Han term and a longer Han term CONTAINING it, from the same document — the short-form / long-form shape |
| `entity_collision` | 8 | unrelated pairs **above the arm-1 0.3 trigram floor** — the `[P:D5-TRGM-1]` class (§2) |
| `entity_designator` | 5 | same length, differing in exactly ONE Han NUMERAL character (第一阶段 vs 第二阶段 — the W4.2 case) |
| `entity_cross_script` | 4 | a Han term beside a Latin token from the same document |
| `claim` | 15 | from the FROZEN session-65 B2 artefacts (§3) |

Builder: `scripts/w8-3-laneZ/vi8_build_pack.py`, deterministic from **seed 20260918**.

## 2. The collision stratum's instrument, made exact — and what measuring it found

Candidates are scored with PostgreSQL **`pg_trgm similarity()`** on **`km_test_z`** (the same
trigram family blocking arm 1's `%` predicate uses), on a database whose ctype is **`C.UTF-8`**,
the same the working database carries, so Han characters classify identically. No model plane;
no write to the working database. The SQL, the per-pair similarity and the ctype are committed
in `pack-meta.json` and `items-key.jsonl`.

⚠ **MEASURED while building the pack, and it changes how this stratum must be read.** Arbitrary
cross-document Han term pairs **almost never reach the 0.3 floor**: over a 1,500-pair sample
drawn from ~11 million candidates sharing at least one character, **exactly ONE** pair reached
0.3. The collision hazard is **not a property of Han text in general** — it is a property of
**name-shaped terms that share a prefix and differ in one character**, which is precisely the
shape E9's own example has (中国石油 / 中国石化, scored 0.4286 in this lane's Z10 replay).

The draw was therefore narrowed, **before any labelling**, to: recurring name-like Han terms
(≥ 3 occurrences in their document, not opening with a function word), same length, sharing a
2-character prefix, neither containing the other. That yields a rich pool (433 of 1,200 sampled
candidates at ≥ 0.3).

⚠ **Construct caveat, stated here rather than discovered later:** lane C's zh corpus is software
documentation, so these terms are TECHNICAL TERMS (`流量管控` / `流量管理` — "traffic control" /
"traffic management"), not organisation names. The referent question is answerable and is the
right one, but the pilot does **not** measure the organisation-name collision class E9's example
came from. A reader of the W8-4 zh ruling must not generalise it there.

## 3. The claim items' provenance, in the charter's own words

The 15 claim items are drawn from the FROZEN session-65 B2 artefacts
(`eval/reports/session-65/e9-b2/p-extract/raw.jsonl` over
`eval/packs/model-validator/zh-scope/p-extract/passages.jsonl`), and are labelled, verbatim:

> **authored zh probe passages under v1.3 (session-65 P-EXTRACT, `trust_label: zh probe pack
> (authored), single-sitting reading`), NOT the B6 corpus**

— a construct difference the W8-4 zh ruling must see.

## 4. Frozen inputs (re-asserted by the sitting script before its first prompt)

| artefact | sha256 |
|---|---|
| `eval/packs/zh-vi8/items.jsonl` (40 items, blinded) | `ba8ec49180b3a06ece487a97055a167efdfc00232a1c874f300964e6293b7923` |
| `eval/packs/zh-vi8/gloss/gloss-sheet.jsonl` | `c74a9ec96c431b4d09834ee90e8e621f00c7f7230f852a7f376484cfdb8e09bc` |
| `eval/packs/zh-vi8/items-key.jsonl` (strata — never shown to any lane) | `2e706f4f85ef63ae2ffbd4c5559b58311e710856e60a55da2eee5764b9a775e1` |
| `eval/reports/session-65/e9-b2/p-extract/raw.jsonl` | `2fd0e0ad305413f8b2398d73ce83c000e78b78c37e540afee255e7a4b15d9931` |
| `eval/packs/model-validator/zh-scope/p-extract/passages.jsonl` | `c9e39d6d205b585fc2bceee764c1b16ca76ddbffc360d40901b50456547e88cf` |
| lane C's raw zh documents | 23 files under `/home/user/source/corpus-prep/zh-sources/` |

## 5. The five lane roles, and the blinding

| step | lane | isolation |
|---|---|---|
| 2 | **gloss lane** — an EN gloss per item so the owner can rule without zh literacy | never sees the ruling task; instructed that losing a distinguishing character makes the ground truth unsound |
| 2 | **the OWNER's sitting** — the ground truth | sees the item and the gloss; never the stratum, the pipeline's verdict or any lane's label |
| 3 | **ruling lanes A and B** | blind to each other, to the owner's ruling, **to the pipeline's verdict and to the item's stratum** |
| 3 | **tiebreak lane C** — 2-of-3 | same blinding |
| 6 | **back-translation lane** | independent of the gloss lane |
| 6 | **fidelity-scoring lane** | independent of both |

**Mechanically enforced**, not merely promised: the builder writes the stratum ONLY to
`items-key.jsonl`; `items.jsonl` carries none of it; the owner's ground truth is written
**outside the shard root** (`eval/reports/session-94/w8-3/lane-Z/vi8/`), its path appears in no
brief, and the scorer refuses to open it until every ruling lane's completion row is in the run
log. `tests/unit/eval_tools/test_vi8_blinding.py` pins all of it.

**Step 8's hazards** (E9 `:1144-1146`): every lane is sharded and checkpointed per shard, and a
blocked item is recorded BLOCKED, never as a disagreement. A run of ≥ 20 identical verdicts is a
keying smell and is re-read before scoring (OI-340).

## 6. Step 7 — the decision rule, verbatim (E9 `:1133-1143`)

> - **PASS** (Fable-zh silver may stand in for zh-literate human adjudication, label
>   `Fable-silver (machine, zh)`): raw agreement ≥ **0.90** on the entity items **and** ≥ 0.90 on
>   the claim items, **κ ≥ 0.80** on each, canary catch ≥ **5/6** in every lane, gloss fidelity
>   ≥ **0.95**.
> - **CONDITIONAL** (silver usable for the collision-class stratum only, or with a mandatory
>   owner spot-check of every disagreement): any one metric between the PASS bar and 0.80 / κ 0.60.
> - **FAIL**: anything below, or a canary catch under 5/6 in any lane, or gloss fidelity < 0.90.
>   Under FAIL, **no B7 zh number may carry a trust label better than "unadjudicated machine
>   output"**, `han_trgm_floor` stays at its pre-registered default, and B7's zh gate rows are
>   recorded but explicitly NOT used to lift any cell out of advisory.
> - **Precedence: canaries → gloss fidelity → agreement → κ. Not re-litigated after numbers exist.**

**Without the owner's ground truth there is NO step-7 verdict.** Step 5 scores the 2-of-3 Fable
silver **against the owner's ruling**; inter-lane agreement is a different quantity. If the
sitting is not held, the scorer records lane labels, canary catch and inter-lane agreement as
**REPORT-ONLY**, emits no verdict, and VI-8 is recorded **W8-4-gated** — never a machine ground
truth.

## 7. Construct validity of the decision rule (a)–(d)

- **(a)** What moves it: the agreement of the 2-of-3 Fable silver with the OWNER's zh ground
  truth — step 5's quantity.
- **(b)** What else: item difficulty (fixed by §1's stratification), the collision instrument
  (§2), shard order and blinding (seeded, committed, stratum-stripped), canary construction, and
  the gloss wording — the last being why gloss fidelity is a defeater.
- **(c) Computed from THIS pack**: 25 entity items ⇒ the agreement statistic moves in steps of
  **0.04**, so 0.90 means "≤ 2 disagreements" and 0.80 "≤ 5"; 15 claim items ⇒ steps of
  **0.067**, so 0.90 means "≤ 1". ⚠ **κ's ceiling depends on marginal balance**: the 8/8/5/4 split
  puts the entity-item same-referent prior near 0.5, where κ is informative, but the claim items'
  prior is NOT controlled, so **κ ≥ 0.80 may be unreachable at any agreement** if the owner's
  ground truth is strongly one-sided. Recorded as a KNOWN ceiling risk; the precedence order
  disposes of it, and it is not re-litigated after numbers exist.
- **(d)** Separation: the **6 canaries per lane shard** are the separation evidence, and the
  scorer is driven over a known-PASS and a known-FAIL synthetic label set before it sees real
  labels. ⚠ Until that scorer run exists the rule is **pre-registered but undemonstrated**, and
  it says so.

## 8. What the builder refused

The first build **REFUSED** with `entity_collision (1, 8)` rather than shipping a 33-item pack
padded to look like 40. The refusal is the reason §2's measurement exists at all.

## 9. Refusals

No gate row, no bar, no trust instrument, no `--write-gates`, no model-plane call at any step
(every lane is an agent, not an endpoint), no write to the working database.
