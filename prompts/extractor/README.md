# prompts/extractor/

> **WHAT IS LIVE (note 2026-12-22):** the unit-indexed mode with the claims prompt that km.toml
> `[extraction.unit_indexed].prompt_variant` names (`xp2d` since R-147-54: the lever table below). Everything here about
> `v1.md`, "DEPLOYED = v1.3" and the `v2` / `v3` arms is history or the rollback path. The stored stamp comes from
> `km.claims.prompt.live_extractor_version()`.

Versioned claim-extractor system prompts. `extractor_version` on stored claim rows
resolves to an exact file here (the km.toml `extraction.extractor_version` prepends the
serving quant, e.g. `qwen3.6-35b-a3b-fp8/extractor-v1.3`). Never hand-edit a published
version — add a new numbered file and bump the config.

> **DEPLOYED = v1.3 (session-30 flip, 2026-08-16).** Owner decision on the a4-r1
> verdict (`eval/reports/session-30/v13-score/verdict-final.md`): `v1.md` was revised
> IN PLACE to the v1.3 content — v1 + the two quoting HARD RULE blocks ONLY (unique-span
> locate + byte-exact copy) — per the design §1.3 flip contract; `EXTRACTOR_VERSION` is
> `extractor-v1.3` and `load_extractor_prompt()` still reads `v1.md` (the FILE is the
> deployed prompt; `v1.3.md` remains the byte-identical arm/history copy). **Pre-flip
> provenance:** every stored row stamped `…/extractor-v1` was produced by the PRE-flip
> v1.md = git blob `b4dafbf59e4c39d502644c505fec66a032c3e3cb` (v1.md @ `e0b0dc9`;
> recover with `git show e0b0dc9:prompts/extractor/v1.md`). The
> scope/polarity vocabulary of v1.1/v1.2 remains NOT deployed (D-IMPL-141 NO-FLIP).
> Mechanism caveat the verdict records: the quoting rules make grounding failures
> punctuation-fold-RESCUABLE (OI-208 tier) rather than preventing them — the gain is
> tier-contingent.

> **⚠ STAMP NOTE 2026-11-16 (session 142 records pass, D-74):** the deployed stamp is no longer
> `extractor-v1.3`. It is `qwen3.6-35b-a3b-fp8/extractor-v1.3-zh-hintenum` (km.toml
> `extraction.extractor_version`; `src/km/claims/prompt.py` `EXTRACTOR_VERSION =
> "extractor-v1.3-zh-hintenum"`): v1.3 → v1.3-zh at the W8-5 G.6c zh flip, then → v1.3-zh-hintenum at
> the Wave 9 opening act row 7 (R-108-18; schema-only, the rendered prompt sha is unchanged). The template
> FILE is still `v1.md` with the v1.3 content. Read the constant in `prompt.py`, never this README, for
> the live stamp.

> **⚠ STAMP NOTE 2026-11-17 (session 142 lane H-VERSION, on pre-store-p — not deployed):** the H-VERSION bump moves
> the stamp again (`extractor-v1.3-zh-hintenum-fa1`, owner R-142-161). `v1.md` now
> carries the v1.3 content PLUS the Farsi additions (fa-pkg patch 0001; `v1.3-fa.md` is the Farsi-only arm copy) PLUS
> the OI-303 D2 bare-negation bullet (R-142-120; `D2-BARE-NEGATION.diff` is the exact delta from `v1.3-fa.md`).
> `v1.3.md` keeps the pre-Farsi text. The extract call states thinking off (OI-798). Read `prompt.py` for the stamp.

> **STAMP NOTE 2026-11-20 (session 142 CAND rebuild, controller D-393; owner R-142-200):** the Farsi additions are OUT
> of `v1.md` again: `v1.md` = `v1.3.md` + the D2 bullet (`D2-BARE-NEGATION.diff`, unchanged, applies to `v1.3.md` at
> offset -7), rendered 174710dc…; fa is first-class in config but held out of every extraction prompt's chunk-tag list
> (`prompt.PROMPT_ENUMERATION_HELD_OUT`), so the list stays `zh|ru|en`. `v1.3-fa.md` stays the archived Farsi arm; the
> `-fa1` name is kept. Since R-142-217 this prompt is the ROLLBACK path only (the live claims prompt is `unit-r5a.md`).

> **CLAIMS-PROMPT LEVER 2026-12-09 (session 146, ADOPT-XP2A; owner R-146-47):** with
> `[extraction.unit_indexed].enabled = true` the claims prompt is chosen by the REQUIRED km.toml lever
> `[extraction.unit_indexed].prompt_variant` (allowed values: `km.claims.unit_extract.PROMPT_STAMPS`), paired with the
> claim stamp's file part. Read `unit_extract.live_prompt_pins` (or `scripts/deploy/extract_prompt_marker.py config`)
> for the bytes a config sends, never this README.
>
> | lever value | files | stamp file part | role |
> |---|---|---|---|
> | `r5a` | `unit-r5a.md` + the relation-step file `relation_step_prompt` names (`relation-step-all-subjects.md` / `relation-step.md`); pins in `unit_extract.py` | `extractor-v2` | Version 2 (R-142-217/220); the rollback value |
> | `xp2a` | `unit-xp2a.md`, `relation-step-xp2a.md`, pins `xp2a-pins.json` (`km.claims.unit_extract_xp1`) | `extractor-v3` | the evaluated arm A (R-146-47) |
> | `xp2d` | `unit-xp2d.md`, `relation-step-xp2a.md`, pins `xp2d-pins.json` | `extractor-v4` | **the live value** (R-147-54): xp2a without the reference-plane rule and the `KNOWN_CONCEPTS` line |
>
> `unit-xp1.md`, `relation-step-xp1.md` and `xp1-pins.json` are the variant FAMILY BASE (the module's default paths,
> the mechanism tests): eval-only, never a lever value (an eval caller's `prompt_variant=` keyword only). The prompt
> and pins files are DATA, written by `eval/tools/xprompt/xp1_pins.py`, never edited by hand.

## v1.md (Wave 4, Task 1)

`docs/extraction-prompt.md` (Rev-2) folded with the M16 amendments plus the OI-5
bare-surface disposition:

- **(a) Bilingual normalization.** Surfaces / `attribute_surface` / `value_raw` / `quote`
  stay VERBATIM in the source language; `value_norm` and canonical enum/identifier tokens
  are ALWAYS English/SI (`МПа` → `Pa`, `принят` → `accepted`, `да` → `true`) regardless of
  source language.
- **(b) Selective reference-plane mode.** When a `KNOWN_CONCEPTS` block is injected
  (`source_type ∈ extraction.reference_plane_source_types`, i.e. textbook/paper — NOT
  standard), the model extracts claims only for listed concepts OR the structural subject
  of the chunk's own `section` heading, and marks `principle`/`finding` claims
  `born_advisory: true`. The loader authoritatively re-derives `born_advisory` at stage
  time (Task 6); the prompt flag is a hint. Off-plane there is no `KNOWN_CONCEPTS` block.
- **(c) `KNOWN_ATTRIBUTES`.** Already in Rev-2 — injected per call (canonical name,
  value_type, unit, aliases); `attribute_hint` = the chosen canonical name or `"new"`.
- **OI-5 bare-surface rule (done here).** Determiner-inclusive examples removed. EN
  surfaces carry no leading article (`XYZ-9000`, not `the XYZ-9000`); RU surfaces are the
  bare designator without an inflected type noun (`ЗД-25`, not `задвижки ЗД-25`). Matches
  the gold convention (`eval/gold/extraction/double-annotation/adjudication.md`, item 1)
  and complements D-IMPL-10, whose scorer `norm()` strips EN determiners only — the RU
  convention MUST be prompt-carried.

`polarity` vocabulary is **`affirms | negates`** (never `denies`), matching the Rev-2
prompt and `km.evalx.goldset`.

## v2.md (Wave 6b Task 1G — landed INERT, not yet active)

Adds the OI-20 `{min,max}/unit_si` envelope so `bounds_anomaly` contradictions can
eventually fire from `principle`/`specification` claims that state a bound or range
(today the extractor only emits the scalar `{mag,unit,si}` point form, so no envelope
ever reaches the store — D-IMPL-33). v2 is v1 verbatim plus:

- **ENVELOPE NORM** — for a `principle` or `specification` claim stating a bound/range
  ("at least", "up to", "between X and Y"), emit `value_norm: {min, max, unit_si}`
  instead of the scalar form; `min`/`max` are nullable (one-sided bounds), `unit_si` is
  the SI-canonical unit token. Point values keep using the existing scalar/date/token/null
  forms unchanged.
- Two new EXAMPLES (a one-sided contract bound, a two-sided reference-plane range).

**This file is not yet loaded by anything.** `km.claims.prompt.load_extractor_prompt()`
still reads `v1.md` only, `EXTRACTOR_VERSION` is `"extractor-v1.3"` (the session-30
quoting flip — NOT v2), and `km.claims.extract._EXT_DEFAULTS["extractor_version"]` is
`"qwen3.6-35b-a3b-fp8/extractor-v1.3"` — asserted by
`tests/unit/claims/test_prompt_v2_envelope.py`. The active version bump (and wiring
`load_extractor_prompt` to select v1 vs v2) happens ONCE in Phase 2's joint
extractor lock (quant + prompt-v2 + thresholds), so that a corpus is re-extracted at
most once. Landing the text now is zero-cost: nothing calls this file yet.

**Name collision (R-142-220):** the production claim stamp `qwen3.6-35b-a3b-fp8/extractor-v2`
(`[extraction.unit_indexed].claim_extractor_version`, `km.claims.unit_extract.UNIT_CLAIM_STAMP`) names
"Version 2", the unit-indexed mode (`unit-r5a.md` + `relation-step-all-subjects.md`). It is NOT this file:
`v2.md` stays unwired, pinned by `test_no_unit_mode_prompt_is_the_inert_v2_file` in
`tests/unit/claims/test_prompt_v2_envelope.py`.

## v3-base.md (SP1-P0 — improved base, A/B baseline arm; not yet wired)

`extractor_version = "qwen3.6-35b-a3b-fp8/extractor-v3-base"`. The improved fine-chunk
base authored for the union-v3 validation A/B (`docs/plans/2026-07-20-extraction-prompt-union-validation-*.md`).
`v1.md` verbatim plus four additive deltas — everything else (JSON envelope, grounding
contract, scope rule, NORMALIZATION contract, `KNOWN_ATTRIBUTES`/`KNOWN_CONCEPTS` markers,
REFERENCE-PLANE MODE block, all six original EXAMPLES) is byte-identical to `v1.md`:

- **Qualifier / value-carry** (the load-bearing fix, targets the truncated-value gap
  0.853→0.568) — carry restrictive and source-attribution qualifiers into the claim; never
  truncate the value before them. Attribution/restrictive text → verbatim `value_raw`
  (source language); *conditions* still → `scope{}`; nothing non-canonical ever enters
  `value_norm` (English/SI only).
- **Verbatim-copy discipline** (hygiene, targets paraphrase gfail) — the quote must be a
  contiguous span copied character-for-character from the chunk; emit the *shortest exact*
  span that contains the value. Phrased as a **copying discipline, not an emission filter**
  (an "only emit if exact" framing would convert a counted gfail into a silent omission —
  OI-29 class). This delta is also where the ≤120-char short-quote guidance is introduced
  (it does not exist in `v1.md`; it is new here, stated inline as "shortest exact span,"
  not "longer is better").
- **v2 quantity envelope** — the OI-20 `{min, max, unit_si}` NORMALIZATION delta, ported
  byte-for-byte from `v2.md` (activates `bounds_anomaly`, D-IMPL-33). Every non-quantity
  normalization stays identical to v1.
- **Two RU exact-quote few-shot examples** (ЗД-25 valve, Насос-3000 pump) demonstrating
  exact long-quote copying + qualifier-carry on Russian passages; all `value_norm`/canonical
  tokens stay English/SI.

**This file is not yet loaded by anything.** `load_extractor_prompt()` still reads `v1.md`,
`EXTRACTOR_VERSION` is `"extractor-v1.3"` (the session-30 quoting flip — not this file),
and `_EXT_DEFAULTS["extractor_version"]` is
`"qwen3.6-35b-a3b-fp8/extractor-v1.3"` (asserted by `test_prompt_v2_envelope.py`). The
A/B harness selects this arm by swapping `load_extractor_prompt()` in-process; the
production version bump is a later, gated SP1 phase.

## v3-agg.md (SP1-P0 — aggressive-completeness A/B arm; not yet wired)

`extractor_version = "qwen3.6-35b-a3b-fp8/extractor-v3-agg"`. `v3-base.md` verbatim plus
ONE additive HARD RULES bullet — everything else (JSON envelope, grounding contract, scope
rule, NORMALIZATION contract, `KNOWN_ATTRIBUTES`/`KNOWN_CONCEPTS` markers, REFERENCE-PLANE
MODE block, all EXAMPLES, and v3-base's four deltas — including the ≤120-char short-quote
guidance introduced by v3-base's verbatim-copy delta) is byte-identical to `v3-base.md`:

- **Exhaustive coverage** (aggressive-completeness) — extract *every distinct* assertion in
  the chunk; do not collapse enumerations (one claim per enumerated item); split compound
  statements into separate claims (one entity+attribute+value each); coverage of the whole
  chunk is a hard requirement. Fine-chunk only — deliberately carries NO super-chunk
  scaffolding (no `DOC_MAP`, `coverage-mark`, `final=`, `chunk_manifest`) despite that being
  the framing of the scratch v3 this instruction's intent was drawn from
  (`docs/progress/session-8/oi77_clean_canon.py`'s `SYSTEM_ADD`). Aggression lives in the
  system prompt only; the user-message shape and output schema are unchanged from
  `v3-base.md`. This instruction is expected to raise recall at some cost to precision
  (quote-grounds-but-reading-wrong claims); that tradeoff is measured by a later judged
  precision sample, not filtered here — no "only emit if confident" language was added.

**This file is not yet loaded by anything.** `load_extractor_prompt()` still reads `v1.md`,
`EXTRACTOR_VERSION` is `"extractor-v1.3"` (the session-30 quoting flip — not this file),
and `_EXT_DEFAULTS["extractor_version"]` is
`"qwen3.6-35b-a3b-fp8/extractor-v1.3"` (asserted by `test_prompt_v2_envelope.py`). The
A/B harness selects this arm by swapping `load_extractor_prompt()` in-process, the same way
it selects `v3-base.md`; the production version bump is a later, gated SP1 phase.

## unit-r5a.md, relation-step.md, relation-step-all-subjects.md (session 142, D-378 — landed DARK; ON since R-142-217)

The extraction candidate of session 142 (FREEZE-R5: R5-ae / R5-ae2), loaded ONLY when
`[extraction.unit_indexed].enabled` is true (km.toml; owner flip). Mechanism: `src/km/claims/unit_extract.py`.

- `unit-r5a.md` — the CLAIMS-pass prompt: byte-equal to the pilot's `eval/tools/extract_pilot/prompts/r5a.md`
  (branch s142-extract-pilot; file sha256 667c6534…; RENDERED sha256 75a83190…, pinned as
  `unit_extract.UNIT_PROMPT_SHA256` — the mode refuses at stage start on any other render). C3's x1bfulls1 prompt
  (arm A lineage: v1.3 + the OI-303 D2 bare-negation sentence; NO Farsi hunk, R-142-200) asking for the chunk's
  entities and relations FIRST, then one entry per numbered locality unit `[[u<k>]]`. Its output is the
  unit-indexed envelope (schema `unit_extract.unit_schema`), translated into the envelope below before validation.
- `relation-step.md` (R5-ae, rendered 21120d85…) and `relation-step-all-subjects.md` (R5-ae2, rendered 5bad8d76…) —
  the RELATION STEP after the claim passes: entities and relations only, given each chunk's stored claim subjects as
  KNOWN SUBJECTS; `[extraction.unit_indexed].relation_step_prompt` chooses (`known_subjects` | `every_known_subject`).

## Output contract

ONE JSON object per input chunk id, wrapped:

```json
{"chunks": {"<i>": {"entities": [...], "relations": [...], "claims": [...]}}}
```

Enforced by `schemas/extractor-output.schema.json` (`additionalProperties: false`
throughout; `char_start`/`char_end` integers ≥ 0; enums for `entity_class`, relation
`predicate`, `modality`, `polarity`, `value_type`, `source_confidence`). `claim.value_norm`
additionally documents (`anyOf`) the v2 `{min,max,unit_si}` envelope shape alongside the
existing scalar/string/object forms — additive only, so v1-style output still validates
unchanged; v1 never emits the envelope shape (see v2.md above).
`src/km/claims/prompt.py` renders the call (`render_extractor_call`) and validates the
response (`validate_extractor_output` → `ExtractorOutputError` with error paths, which
Task 6's repair retry replays).
