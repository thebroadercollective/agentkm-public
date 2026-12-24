# PREREG — OI-380 stage 1 machine tension adjudicator certification — DRAFT (NOT PINNED)

Status: **DRAFT.** No tag. Every bar is REPORT-ONLY until the pin (construct rule; D-IMPL-191). The bar SHAPES,
known-worse arms, canaries and L1 are those of eval/reports/session-116/lanes/t380/PLAN.txt row 1 (rev 1.2); the
numbers wait on the pilot's (c) and W3's per-cell counts.

**Header (r2 NIT-2).** Stage 1 authorizes ZERO machine dismissals anywhere in Wave 8: on `km` by R-109-32, on any
other store because none is certified. The only machine writes are the W1 rehearsal's, on the throwaway clone
`km_t380`, reverted and verified clean.

## Pinned question (R-116-21)

One question for every tension type, requirement_gap included: **"can both statements be true of the same subject
under the same conditions?"** No abstain arm and no second question (owner ruling R-116-21, 2026-09-30). The
machine may dismiss requirement gaps; the requirement_gap dismiss rate is REPORTED as a reading of an owner-accepted
property, never gated.

## Declared POST-HOC correction — the gold floor (R-116-22, D-a option (iii))

Declared after the pilot labels were read: both blind Fable passes called the two principle x observation
`bounds_anomaly` floor rows "not a conflict", which fired the v0 void rule. The v0 floor mapping (the producer's
mint class: hard / requirement_gap / governance / bounds_anomaly = genuine, `none` = spurious) disagreed with the
pinned question in both directions. It is REPLACED, for all 66 rows of eval/gold/contradiction/pairs.jsonl, by the
committed rule `floor-referent-v1` (eval/tools/tension_cert/canary.py, `referent_label`):

| arm | shape | label |
|---|---|---|
| R1 | scope_compatible is false | s |
| R2 | the two claims have different modalities (norm / specification / decision / projection vs an instance) | s |
| R3 | same modality, normalised values equal | s |
| R4 | same modality, normalised values differ (no tolerance band) | g |

Result: g 11 / s 55 (R1 7, R2 24, R3 24). The floor stays WEAK evidence (distinguishable by form), reported beside
the real-canary reading and never a void trigger; the void keys on REAL known-genuine canaries (L1(i)).

**Open for the PREREG review (not decided here):** the blind labellers disagree with R2 on the norm x instance rows —
both passes call the requirement_gap rows and the decision x specification governance row `g` while calling the
principle x observation rows `s` (PILOT-READING §2b). Either R2 is narrowed (e.g. requirement x instance -> g) or the
rubric's "a person curating this knowledge base would need to see this pair" clause is aligned with the pinned
question. Any change is a further declared post-hoc edit, made before the pin.
