> **SESSION 101 (W8-4 step 5 row E): THE REBUILD WAS ATTEMPTED AND THE BUILDER REFUSED.
> VI-8 is recorded W8-4-GATED, and "do not sit it" below STANDS — it now refers to the pack
> in this directory, which is unchanged from session 94.**
>
> The four rules below were implemented (`scripts/w8-3-laneZ/vi8_build_pack.py`) and the
> entity-pair draw was re-sourced from term positions. Two findings stopped it, both
> measured and committed under `eval/reports/session-101/step5/vi8/`:
>
> 1. **`entity_same` cannot be filled from these 23 sources.** VI-8 asks "do these two
>    surfaces name the SAME entity?", so a same-entity stratum must hold pairs the corpus
>    EQUATES. Drawing them by a string relation (containment, a shared prefix) yields
>    section-heading compounds whose honest answer is "no" — which is what the session-94
>    pack did, and what a first rebuild did again: its expected ground truth was ~24 "no" of
>    25, under which raw agreement >= 0.90 is reachable by answering "no" to everything and
>    the pre-registered kappa >= 0.80 is unreachable. Drawn from STATED co-reference (a
>    shared Latin gloss, or 又称/简称/…) the corpus yields **0 pairs over the draw pool and 1
>    over the loosest pool, against the pre-registered 8**
>    (`rebuild/pool-census.json`, key `entity_same_supply_stated_aliases`), so the builder
>    refuses:
>    `rebuild/round2-refusal.txt`, rc 1. The three other entity strata DO fill, and
>    `entity_cross_script` now draws real glossed pairs (数据集 / dataset).
> 2. **The mechanical "sentence-interior-only" rule is a draw invariant, not a criterion.**
>    It reads 0 on any pack this builder emits (the pool is pre-filtered by it) and on the
>    pack below it reads 20 of 25 — but compared as SETS against the blind gloss reader's 17
>    it overlaps on 15, and two of its five one-sided items are chapter designators
>    (第三章|第五章, 第十三章|第十五章), terms by any reading
>    (`census/known-worse-set-comparison.json`). What it measures is term-position occupancy
>    in these 23 files. The draw's own screens (`name_shaped`, recurrence) are the real
>    fragment defence, and neither is a gate.
>
> The rebuilt-but-refused artefacts, the round-1 pack that this review struck, and all three
> blind gloss readings are kept under `eval/reports/session-101/step5/vi8/` as history.

# VI-8 — a CONSTRUCT DEFECT in this pack, found by the gloss lane. **Do not sit it.**

**Status: the pack is BUILT and FROZEN, the gloss lane has RUN, and the pack must be REBUILT
before the owner sits it.** No ruling lane has seen an item; the owner's sitting has not been
held and must not be scheduled against this pack.

## What the gloss lane found

The gloss lane was asked only to render each item in English. Unprompted, it reported that
**most entity-pair surfaces are not terms at all — they are sentence fragments cut mid-phrase**,
and it listed them by item id. Cross-checked against the key file:

| | |
|---|---|
| entity-pair items | 25 |
| judged fragment-shaped by the gloss lane | **17** |
| of those, in `entity_same` | 7 of 8 |
| of those, in `entity_collision` | 7 of 8 |
| of those, in `entity_cross_script` | 3 of 4 |
| item pairs whose A-side is the SAME surface (`vi8-024`, `vi8-027`, both `第三章`) | 2 |

Examples the lane named: *"…on implemented-了/的"*, *"can also at/将"*, *"let's see what
happens"*. Four pairs put a Chinese string against a bare Latin token (`架构` vs `bean`,
`标记为` vs `sizeof`).

## Why this is a defect and not a caveat

VI-8's entity question is **"do these two surfaces name the SAME entity?"** For a sentence
fragment the answer is not "no" — it is *"neither surface names an entity"*, which the answer
scale cannot express. A lane forced to answer y/n on such an item produces a verdict that is an
artefact of the instruction, not a reading of the data, and the agreement statistic computed
over it measures **lane compliance, not lane competence**.

That is precisely the failure the project's construct-validity rule names: *a criterion whose
reading is more sensitive to the implementation than to the thing measured is not a criterion*.
Sitting the owner on it would spend the owner's time producing a ground truth nobody could
read, and step 7's bars would then be computed against it.

## The cause, in the builder

`vi8_build_pack.han_terms` takes **maximal Han runs** out of the document text. In Chinese prose
a maximal Han run IS a clause — word boundaries are not marked — so the extractor yields
fragments by construction. The §2 name-likeness filter (recurrence ≥ 3, no function-word prefix)
removed the worst of them and was enough to fill the collision stratum's TRIGRAM property, but
it does not make a run a TERM.

## The fix, for the rebuild (not applied here — it changes the frozen pack)

Draw entity surfaces from **term positions**, not from prose:

1. headings (`<h1>`–`<h4>`, markdown `#` lines, and the `section` field where present);
2. list items and table cells that are Han-only and short;
3. `<code>` / backticked spans adjacent to Han text, for the cross-script stratum;
4. reject any candidate whose document occurrences are all inside a sentence — i.e. require at
   least one occurrence bounded by markup or punctuation on both sides.

Then re-apply §2's trigram screen on the survivors. The collision stratum will be smaller; if it
cannot be filled, **the builder refuses, as it already did once**, and the stratum is either
re-sourced or the pilot is recorded W8-4-gated.

## What is kept from this cycle

* the builder, its refusal behaviour and the measured trigram finding (§2 of the PREREG);
* the 15 CLAIM items, which are drawn from the frozen B2 artefacts and are **unaffected** — the
  gloss lane read them without difficulty and flagged only neutral record oddities;
* the gloss lane's own output, which did exactly its job: it found this by rendering honestly
  rather than smoothing over the fragments;
* the sitting script, its sealing and its self-test, which are pack-independent;
* the blinding tests, which are pack-independent.

## Disposition

**VI-8 is recorded W8-4-GATED** unless the controller wants the rebuild inside this phase. Under
the pre-registration's own fallback that means: no step-7 verdict, and the W8-4 zh ruling loses
this quality input — which the charter anticipated (`[fold: MAJOR-7]`). The lane's judgement is
that a W8-4-gated pilot is strictly better than a sitting held over 17 unanswerable items.
