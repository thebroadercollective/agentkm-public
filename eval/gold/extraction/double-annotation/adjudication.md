# Extraction gold — double-annotation adjudication (M28, Wave 1 Task 16)

Date: 2026-07-06. Adjudicator: third agent (independent of the gold authors and of
annotator B). Governing baseline for verdicts: `docs/extraction-prompt.md` (the only
instruction annotator B saw) plus the gold set's own established conventions.

## Process

1. `sample.jsonl` = seeded 10% sample of the extraction suite (40 of 392 passages,
   stratified draw; ids stride by 10 within the generated file — 35 generated plus
   5 authored passages).
2. Annotator B annotated **blind**: passage text + `docs/extraction-prompt.md` only —
   no access to the main gold, the worldspec, or the corpus docs (hence
   `doc: ""`, `doc_char_start: 0` on `annotator-b.jsonl` lines).
3. Agreement computed with `km.evalx.scoring.extraction.score_extraction`,
   **annotator-B-as-prediction** against the current main gold for the sampled ids
   (gold = the union of `passages.jsonl` + `passages-authored.jsonl` filtered to the
   sample). Pinned claim-match key: `norm(entity_surface)`, `norm(attribute_surface)`,
   `norm(value_raw)` equal AND spans overlap; modality excluded from the key.
4. One scoring-only coercion: annotator B emitted JSON booleans for boolean
   `value_norm`; the `GoldClaim` model (and gold convention) uses the strings
   `"true"`/`"false"`. Coerced bool→string before validation. `value_norm` is not
   part of the match key, so this does not affect agreement.

## Measured agreement (annotator B vs pre-adjudication gold)

Claim level (the M28 agreement statistic):

| metric | value | fraction |
|---|---|---|
| claim precision | 0.21951219512195122 | 9/41 |
| claim recall | 0.23684210526315788 | 9/38 |
| **claim F1** | **0.22784810126582278** | 18/79 |
| modality accuracy (matched claims) | 1.0 | 9/9 |

Informative (not adjudicated at item level; same run):
entity F1 0.3247863247863248, link_precision 0.25, link_recall 1.0.

Recorded in `manifest.json` as
`"annotation": {"double_annotated": 40, "agreement_claim_f1": 0.22784810126582278, "adjudicated": 32}`.

## Systemic finding (drives 24 of the 32 disagreements)

Gold pins the **minimal distinguishing surface** for `entity_surface` (bare designator:
`GT-80 mechanical seal`, `ЗД-25`, `Насос-3000`). Annotator B, following the prompt's
examples (`"the storage system"`, `"the XYZ-9000"` — determiner included) and its
"Emit entity SURFACE FORMS as written" rule, emitted the full as-written noun phrase
(`the GT-80 mechanical seal`, `задвижки ЗД-25`, `насоса Насос-3000` — with English
determiners or Russian type nouns in their inflected form). Both variants are verbatim
substrings of the passage; the pinned claim-match key (`norm(entity_surface)` exact
equality) treats them as different claims, so nearly every otherwise-identical claim
pair failed to match.

Adjudication: the gold convention is retained (see "Conventions pinned" below), so
these items are **gold-correct**. But this is a real eval-validity hazard, flagged for
the wave gate: a live extractor driven by the current prompt will reproduce annotator
B's convention and be systematically penalized. Before the Wave 4 extraction gate,
either (a) the extractor prompt gains an explicit surface-form rule + examples matching
the gold convention (prompts are versioned in `prompts/extractor/`), or (b) the scorer's
`_norm` gains leading-determiner/type-noun stripping (a Wave-1-pinned metric definition;
changing it needs a plan amendment via the addendum). Related inconsistency, out of this
task's sample scope: `passages-authored.jsonl` itself mixes conventions (40 of its 93
claims use article-bearing surfaces such as `the PKL-40 controller`; `passages.jsonl`
uses bare surfaces in all 301 claims).

## Adjudication — verdict per disagreement item

Reason codes:

- **SURF** — entity-surface convention divergence described above → gold-correct.
- **CANON** — gold's canonical-token convention governs (`value_norm` enum tokens,
  scope keys/values, unit tokens, canonical attribute names); field not in the match
  key and/or gold token is the registry canonical → gold-correct.
- Free-text reasons where the item is substantive.

| # | id | disagreement (gold vs B) | verdict | reason |
|---|---|---|---|---|
| 1 | ext-0011 | `GT-80 mechanical seal` vs `the GT-80 mechanical seal` | gold-correct | SURF |
| 2 | ext-0031 | `ЗД-25` vs `задвижки ЗД-25`; modality `specification` vs `requirement` | gold-correct | SURF; plain indicative statement ("равен 4 МПа") with no normative marker — modality follows assertion form, not source_type; gold uses `requirement` only for marked normative sentences (cf. ext-0011/0041) |
| 3 | ext-0041 | `centrifugal pump` vs `the centrifugal pump` | gold-correct | SURF |
| 4 | ext-0051 | surface; B `value_norm.si = null` for dB(A) | gold-correct | SURF; si for dB(A) is informative (not in key), gold carries 80 |
| 5 | ext-0061 | `Вихрь-120К` vs `изделие Вихрь-120К` | gold-correct | SURF |
| 6 | ext-0071 | `DF-7 electromagnetic flow sensor` vs `the DF-7 …` | gold-correct | SURF |
| 7 | ext-0081 | `NS-3000` vs `the NS-3000` | gold-correct | SURF |
| 8 | ext-0091 | `Nasos-3000 centrifugal pump` vs `the Nasos-3000 …` | gold-correct | SURF |
| 9 | ext-0101 | `NS-3000` vs `the NS-3000` | gold-correct | SURF |
| 10 | ext-0111 | `NS-3000` vs `the NS-3000` | gold-correct | SURF |
| 11 | ext-0121 | `Насос-3000` vs `насоса Насос-3000` | gold-correct | SURF |
| 12 | ext-0131 | `DF-7 electromagnetic flow sensor` vs `the DF-7 …` | gold-correct | SURF |
| 13 | ext-0141 | B-only claim: (`Atlas Industrial LLC`, `commissioning support`, `commissioning support is available`, boolean true) — gold had no claims | **gold-fixed** | The passage genuinely asserts the fact ("commissioning support is available from Atlas Industrial LLC"); the generator authored this sentence as homonym-trap decoration and emitted no gold claim, but under gold's own conventions it is a grounded boolean claim (cf. ext-0061). Claim added to `passages.jsonl` (surface per gold convention; span (64,124) verified against the text). |
| 14 | ext-0161 | B-only claim: (`the Vikhr-120`, `intended media`, text "designed for abrasive media") | gold-correct | Type/purpose descriptor sentence ("is a slurry pump designed for abrasive media") is absorbed into the entity (`type_guess`), matching the gold-wide convention (zero text-valued purpose claims in 394 gold claims); conservative-extraction rule favors omission |
| 15 | ext-0171 | surface; scope `{"impeller": "standard"}` vs `{"impeller": "standard trim"}` | gold-correct | SURF; CANON (scope values are canonical tokens) |
| 16 | ext-0181 | `VH-120` vs `the VH-120`; scope value as #15 | gold-correct | SURF; CANON |
| 17 | ext-0191 | surface; scope key `mode` vs `duty` | gold-correct | SURF; CANON (canonical scope keys) |
| 18 | ext-0201 | `ЗД-25` vs `задвижки ЗД-25` | gold-correct | SURF |
| 19 | ext-0211 | `Насос-3000М` vs `насоса Насос-3000М`; unit `degC` vs `°C` | gold-correct | SURF; CANON (unit tokens) |
| 20 | ext-0221 | `Насос-3000М` vs `насоса Насос-3000М` | gold-correct | SURF |
| 21 | ext-0231 | `centrifugal pump` vs `the centrifugal pump class`; attribute `efficiency` vs `typical efficiency` | gold-correct | SURF; "typical" qualifies the value (hedging, already carried by `approximate`), not the attribute; canonical attribute names preferred per prompt |
| 22 | ext-0261 | surface; modality `observation` vs `finding` | gold-correct | SURF; measured property of a **specific instance** (NS-3000) → `observation`; gold reserves `finding` for study-level empirical results (paper stratum: 18 observation / 4 finding, deliberate split). Prompt taxonomy overlap noted for a future prompt rev. |
| 23 | ext-0281 | surface; modality `observation` vs `finding` (RU) | gold-correct | same as #22 |
| 24 | ext-0291 | `Orion modernization program` vs `the Orion modernization program` | gold-correct | SURF |
| 25 | ext-0311 | `ДФ-7` vs `датчика ДФ-7` | gold-correct | SURF |
| 26 | ext-0321 | `Vikhr-120 slurry pump` vs `the Vikhr-120 slurry pump` | gold-correct | SURF |
| 27 | ext-0341 | `Насос-3000` vs `насоса Насос-3000` | gold-correct | SURF |
| 28 | ext-auth-0004 | B-only claim: (`the Russian edition of the manual`, `firmware described`, `firmware 3.0`) | gold-correct | Cross-reference note about another document edition, not a knowledge claim about the subject equipment; `firmware described` is not a stated attribute of an entity under extraction — conservative rule; the sentence exists to seed the firmware-scope trap, whose two real claims are golded |
| 29 | ext-auth-0024 | value_raw `140 °C` vs `до 140 °C` | gold-correct | The bound marker "до" (up to) is already encoded in the attribute `максимальная рабочая температура`; gold value_raw convention for quantities = number + unit as written (cf. the sibling EPDM claim `90 °C` from "составляет 90 °C") |
| 30 | ext-auth-0034 | value_raw `взрывозащищённое исполнение не предусмотрено` vs `не предусмотрено`; polarity `affirms` vs `negates` | gold-correct | Gold-wide boolean-negation convention: value_raw = full predicate phrase, `value_norm: "false"`, `polarity: affirms` (asserting that the capability is absent). B's `negates` + `value_norm false` double-encodes the negation (reads as "not(not provided)"). Prompt ambiguity noted: its polarity example ("does not support jumbo frames" = negates) needs a boolean-claim clarification in a future prompt rev. |
| 31 | ext-auth-0044 (ПКЛ-40) | `ПКЛ-40` vs `контроллер ПКЛ-40`; scope `{}` vs `{"line": "вторая линия"}`; span extent | gold-correct | SURF; "на второй линии" disambiguates **which unit** was replaced (entity identity), not a condition under which the value holds; B's scope value also violates the canonical-token language policy. Span extents overlap, not in the key. |
| 32 | ext-auth-0044 (ЗД-25) | `ЗД-25` vs `задвижки ЗД-25`; value_norm `accepted` vs `accepted_into_service` | gold-correct | SURF; CANON (registry enum token) |

Verdicts: **31 gold-correct, 1 gold-fixed** (item 13).

## Applied corrections

- `passages.jsonl`, line `ext-0141`: appended the claim adjudicated in item 13
  (entity `Atlas Industrial LLC`, attribute `commissioning support`, boolean,
  value_raw `commissioning support is available`, `value_norm: "true"`,
  modality `specification`, span quote `commissioning support is available from
  Atlas Industrial LLC`, offsets (64, 124) — verified `text[64:124] == quote`).
- `km-eval hash --suite extraction --write` re-run afterwards (content_hash refresh;
  item_count and strata_counts unchanged — the fix adds a claim, not a passage).
- Post-adjudication agreement, informative (same scorer, same sample, fixed gold):
  claim precision 0.24390243902439024 (10/41), recall 0.2564102564102564 (10/39),
  F1 0.25.

## Conventions pinned by this adjudication (for future annotators)

1. `entity_surface` = the minimal distinguishing surface as it appears in the text:
   bare designator/name without leading determiners (EN) and without inflected type
   nouns (RU). `Насос-3000`, not `насоса Насос-3000`; `GT-80 mechanical seal`, not
   `the GT-80 mechanical seal`.
2. Boolean negation: `value_raw` = the full predicate phrase as written,
   `value_norm` = `"false"`, `polarity` = `affirms`. `negates` is reserved for negated
   non-boolean assertions.
3. Quantity `value_raw` = hedge? + number + unit as written; bound words ("до",
   "up to") stay out when the attribute already names the bound (maximum/minimum).
4. `observation` for measured/reported properties of a specific instance (even in
   papers); `finding` only for study-level empirical results.
5. Scope keys and values, `value_norm` enum tokens, and unit tokens are canonical
   English/SI registry tokens, not surface strings.
6. Attribute names: canonical (`efficiency`), with hedges/qualifiers carried by
   `source_confidence`, not the attribute surface.

## Flags for the wave gate / integrator

- The SURF divergence (see "Systemic finding") is the reason measured agreement is
  0.2278 rather than ≈0.95: 24/32 disagreements are the same convention split, on
  claims otherwise identical in attribute, value, span, modality, and hedging.
  Content-level agreement is high; key-level agreement is what the number measures.
- `docs/extraction-prompt.md` / `prompts/extractor/v1.md` examples conflict with
  gold convention 1 above — must be reconciled before any live extraction gate.
- `passages-authored.jsonl` mixes surface conventions internally (40/93 claims
  article-bearing); not sampled disagreements, left unchanged here.
- The ext-0141 correction lives in the generated `passages.jsonl`; re-running
  `eval/tools/generate_corpus.py` over this tree would regenerate the file **without**
  the fix. If the generator is ever re-run, either port the fix into the generator or
  re-apply it (this file is the record).

## Postscript (2026-07-06) — norm() amendment and recomputed agreement

The Wave-1 devil's-advocate gate accepted option (b) from the "Systemic finding"
above (gate finding G17): the scorer's pinned `norm()` in
`km.evalx.scoring.extraction` now strips ONE leading English determiner
(`"the "`, `"a "`, `"an "`) after casefolding, when followed by more text. This
reconciles the extractor prompt's determiner-inclusive surface examples with the
gold sets' bare-surface convention (Conventions pinned, item 1) at the metric
level. Russian inflected type nouns (`задвижки ЗД-25`, `насоса Насос-3000`) are
deliberately NOT stripped — those remain a prompt-convention question for the
extractor prompt rev flagged above.

In the same change set (gate findings G1/G10), `passages-authored.jsonl`'s own
40 article-bearing claim surfaces (plus the matching entity/relation surfaces)
were normalized to the pinned bare-surface convention, ext-auth-0015's
self-referential claim (`entity_surface` == `attribute_surface` == "NPSH margin")
was dropped as unattachable under the prompt's conservative rule (the passage
contains no centrifugal-pump surface to re-attach the 1.5 m guidance to), and
ext-auth-0015 claim 1 gained its stated cold-water validity scope
(`{"water": "cold"}`) per gate finding G14.

Agreement recomputed with the same method as above (annotator-B-as-prediction
via `score_extraction`, same 40 sampled ids, bool→string `value_norm` coercion),
against the post-fix gold and the amended `norm()`:

| metric | value | fraction |
|---|---|---|
| claim precision | 0.6097560975609756 | 25/41 |
| claim recall | 0.6410256410256411 | 25/39 |
| **claim F1** | **0.625** | 50/80 |
| modality accuracy (matched claims) | 0.96 | 24/25 |

Informative, same run: entity F1 0.6495726495726496, link_precision 0.25,
link_recall 1.0. The residual disagreements are dominated by the Russian
type-noun convention split (not covered by the determiner amendment) and the
CANON-token items adjudicated above. `manifest.json`'s annotation block now
records `agreement_claim_f1: 0.625` with the pre-amendment figure preserved as
`agreement_claim_f1_pre_normfix: 0.22784810126582278`.

## Erratum (2026-09-27, session 109, OI-487 lane T row T.2) — convention 6 clarified; convention 3 applied to four rows

Convention 6 above ("Attribute names: canonical (`efficiency`) …") is NOT rewritten; this erratum states how
it is read. "Canonical" means the canonical PROPERTY — the bare, qualifier-free name of the property — written
in the SOURCE language of the passage, never a translation into English. That is what the gold has always done
(every gold attribute surface is in its passage's script: en → Latin 215, ru → Cyrillic 171, zh → Han 84;
`mixed` passages carry either — lane T probe `eval/reports/session-109/lanes/t/probes/p02_gold_rows.out.txt`),
and it is what the deployed extractor prompt asks for when no KNOWN_ATTRIBUTES list is supplied, as in the eval
("surface / attribute_surface / value_raw / quote: VERBATIM in the source language"). An extractor answer that
names a ru/zh property in English (e.g. `status` for `статус` / `状态`) deviates from the prompt; it is not a gold
defect. The session-108 T1 classifier's item (e) (T1D-022/043/044/056) is disposed by this reading, with no row
change. Pinned by `tests/unit/eval_tools/test_gold_patch.py::test_gold_attribute_surfaces_are_in_the_passage_language_script`.

Convention 3 applied as written, UNIFORMLY (route (a) of the lane-T Fable r1 review, MAJOR 2): every gold claim
whose quote carries a bound phrase CONTIGUOUS with the value while the attribute names no bound now keeps that phrase
in `value_raw` (`value_norm` unchanged, the point value). Before this patch the practice was bound-OUT on all 478
claims (0 pre-patch claims carried a bound inside `value_raw`), i.e. the pinned text and the practice disagreed.
Route (a) — follow the text — was chosen over route (b) — rewrite the text to the practice — because (1) the text is
the pinned M28 convention every later annotator was told to read; (2) the W2 world's Fable revalidation (session 58,
D-IMPL-228) already applied the text (`eval/synthetic-run/worldspec-w2.revalidation-patch.jsonl`: ext-0254 "no later
than 10 February 2026"); (3) dropping the bound turns an inequality ("not below 70 %") into a stated value ("70 %"),
which is a fidelity loss the point `value_norm` cannot recover. The census (lane T probe
`eval/reports/session-109/lanes/t/probes/p09_bound_census_wide.py`, word-boundaried, bounds before AND after the value,
over the pre-patch suite) listed 12 candidates. PATCHED (8): ext-0010 `no later than 30 September 2025` (classifier
T1D-008; generated — carried by `eval/corpus/worldspec.revalidation-patch.jsonl`); authored — carried by
`eval/gold/extraction/patches/oi487-t2.jsonl`, applied by `eval/tools/gold_patch.py`: ext-auth-0015 `above 1.2 m`,
ext-auth-0030 `не более 6,3 МПа`, ext-auth-0032 `не опускается ниже 1,2 м`, ext-auth-0033 `до 148 °C`, ext-auth-0037
`не должен превышать 80 дБ(А)`, ext-auth-0041 `не менее 1,5 м`, ext-auth-0042 `не ниже 70 %`. NOT patched (4):
ext-auth-0013 (`above the required value` defines what the margin is measured from, not a bound on 1.5 m);
ext-auth-0018 (`stay within a noise level of 80 dB(A)` — the attribute noun separates the bound from the value, so no
contiguous verbatim `value_raw` can carry it; its ru sibling ext-auth-0037 is contiguous and patched). NEW READING of
item 3 (the pinned text is silent on it): a bound applies to `value_raw` only when it is CONTIGUOUS with the value; a
bound separated from the value by other words (here the attribute noun) is a recorded residual, not a patch; ext-auth-0022 (`discussed above`, discourse); ext-auth-0024 (the attribute `максимальная
рабочая температура` names the bound, so `до` stays out). No row is hand-edited: the generator reproduces
`passages.jsonl` from its carrier (seed 42) and `gold_patch.py verify` proves the authored file is its base plus the
patch. The pre-patch suite (content_hash `9eb1cb4a…`, the gold every session-107/108 T1 run was scored against) is
reconstructed by `python eval/tools/gold_patch.py base-suite --out DIR`. Considered and NOT changed (reasons in the
patch header): T1D-004/006 (the gold already scopes nominal/peak by `scope.mode` — present in the classifier's own
input — so its "no scope" reason is refuted by the committed rows), T1D-037 (labelled a true miss; the inflected
surface is the only verbatim form), T1D-016 (single labeller, alt SPURIOUS; item 14's omission precedent). None of the
patched rows is in the M28 double-annotation sample, so the recorded agreement (0.625) is unaffected.
