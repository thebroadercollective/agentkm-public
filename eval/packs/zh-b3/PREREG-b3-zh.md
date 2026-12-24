# PREREG — E9 B3, the zh extraction arm: the zero-tolerance sub-rule and its report-only census

pinned_tag: w8-4-pin-b3-zh-prereg-rev3

> **Rev 2 — 2026-09-22 (session 102), BY CITATION. Read §6 before §4.** Everything in §1–§5 is
> the Rev-1 text, unmutated and still the record of what was pre-registered in session 94. §6 is
> the revision: it re-pins the frozen inputs as they are at the revision commit (⚠ **§4's
> `v1.4.md` sha was STALE**), strikes one sentence of §4b by citation and adds the two clauses
> that superseded it, freezes the zh pack **by sha256 instead of by path**, states which bars are
> GATED and which are report-only, writes B3-G2's per-stratum rule with `link_precision`'s
> reference / band / floor, names the known-worse pair and its DIRECTION before any score exists,
> and fixes the replicate runs. **This file carries no `pinned_tag:` line: pinning it is the
> controller's act, and until it is pinned nothing measured under it is pre-registered (OI-386).**

**Status (Rev 1): pre-registered 2026-09-18 (session 94, W8-3 lane Z), UNPINNED, and it gates
nothing in W8-3.** The leg it pre-registers is **W8-4 step 5** (the v1.3-vs-v1.4 effect leg on lane C's frozen
track-3 pack, with the extract engine served). This file exists now because a pre-registration
authored after the numbers exist is not a pre-registration, and because lane C's pack is already
frozen.

Registry row: **OI-278**. Governing decisions: D-IMPL-191 (a behavioural delta shows its effect
offline first, and every zero-tolerance rule names a NON-MODEL mechanism), D-IMPL-246 (construct
validity (a)–(d) before a criterion is read), D-IMPL-278 decision 1 (a diagnostic is not a gate).

---

## 1. What the B2 reading actually measured, and why the row's mechanism is wrong

The session-65 B2 P-EXTRACT probe recorded 327 claims over 20 authored zh passages: 5/5 batches
schema-valid, quotes exact passage substrings 327/327, **literal offsets right 2/327**, and 1 of 325
quotes non-unique. OI-278 concluded that production is immune "by construction" because it "derives
offsets from a unique quote occurrence via `_locate_quote` and ignores the model's numbers".

**That is true of the cross-attribution path only, and it is corrected here by citation.** The
primary staging path is `km.claims.extract._stage_claim` (`src/km/claims/extract.py:1360`). Its first
act (`src/km/claims/extract.py:1400`) compares the model's own offsets against the quote and, **when
they slice to it, adopts them as they stand — with no uniqueness test**. Only when they do not does
the unique-`find` → whitespace-insensitive → whitespace-stripped → punctuation-folded ladder (OI-208)
run. `km.claims.extract._locate_quote` (`src/km/claims/extract.py:1230`), which does require a unique
match at every tier, has exactly ONE caller in `src/km` — the sibling re-attribution path at
`src/km/claims/extract.py:1338`.

**Measured on the real function** (`eval/reports/session-94/w8-3/lane-Z/probes/p1_stage_claim_paths.txt`,
pinned by `tests/unit/claims/test_span_grounding_paths.py`):

| fixture | occurrences in chunk | model offsets verify | outcome |
|---|---|---|---|
| four-character Han quote, offsets on the 2nd occurrence | 2 | yes | **staged at the model's offsets**, recovery counter 0 |
| the same quote, wrong offsets | 2 | no | **dropped** at the grounding gate |
| a unique quote, wrong offsets | 1 | no | recovered by the unique-match ladder |

What IS true by construction is **byte-exact grounding**: `ground_claim`
(`src/km/claims/extract.py:1456`) is checked on every claim, so a recorded span always slices to its
quote.

---

## 2. The rules

### B3-ZT-1 — ZERO TOLERANCE: byte-exact grounding

> For every claim the arm emits, the canonical slice at the recorded offsets equals the recorded
> quote, byte for byte. **A single violation FAILS the arm.**

**Non-model mechanism** (D-IMPL-191's companion rule): `ground_claim` in the staging path, plus the
post-hoc byte comparison in the leg's own scorer. A prompt is never a mechanism.

### B3-R1 — REPORT-ONLY: the location-source census

Per arm, defined on the counters the staging path **already keeps** (the extraction module is granted
to lane Z at the attribute-token lines only, so no counter is added):

| number | source |
|---|---|
| `raw_claims` | counter |
| `offsets_recovered` | counter — the unique-`find` tier; the whitespace-insensitive tier shares it |
| `offsets_recovered_ws_stripped` | counter |
| `offsets_recovered_punct_fold` | counter |
| `grounding_failures` (= **dropped**) | counter |
| `overlap_dropped` | counter |
| **located by the model's own offsets** | DERIVED: staged − Σ recovered − re-attributed |
| **`non_unique_quote_accepted_through_model_offsets`** | OFFLINE, by `scripts/w8-3-laneZ/b3_location_census.py` |
| **`drop_rate`** = `grounding_failures / raw_claims` | OFFLINE, same script |

The two offline numbers are recomputed from the A/B driver's per-claim records — each carries the
quote, the model's local offsets and the canon span as claimed
(`eval/tools/ab_extract_driver.py:758-767`) — joined to the frozen pack's chunk text.

**Reported per arm, never gated.**

### The declared mover

E9 W3.1's offset clause ("`text[char_start:char_end]` must equal the quote exactly") is a **v1.4
prompt clause acting directly on offset accuracy**. Therefore:

> **The drop rate is an ARM number, not a property of the pack's Han quote lengths.** It is a joint
> function of quote uniqueness AND the model's offset accuracy (B2: 2/327 literal offsets right under
> v1.3), and v1.4 can lower it without widening a single quote. Any reading of the W8-4 effect leg
> that treats the drop rate as a pack constant is wrong.

---

## 3. Construct validity (a)–(d) for B3-ZT-1

- **(a) What property of the measured thing moves it.** Whether a recorded span slices to its quote —
  the provenance invariant (CLAUDE.md invariant 1).
- **(b) What else moves it.** Canon drift between the pack's freeze and the leg — which is why the
  pack's sha256 is pinned in §4 and re-asserted at read time. Nothing in the prompt, temperature,
  batch shape or serving stack can move it.
- **(c) Its floor and ceiling under the arms' REAL emissions.** **Both 1.0**, by construction: the
  only alternative to a correct span is a DROP, never a wrong span (measured — fixture B above).
  **A rule whose floor equals its ceiling is a CONSTRUCTION CHECK, not a discriminator**, and it is
  pre-registered as one. The discriminating numbers are B3-R1's, and they are report-only.
- **(d) Evidence it separates a known-better from a known-worse case.** On the MECHANISM, which is
  all a construction check may claim: the pin tests show a mutated writer that trusts the model's
  numbers unconditionally producing a span that fails the predicate, and show the three location
  sources being told apart. **It does not separate arms, and is not read as if it did.**

---

## 4. Frozen inputs (re-asserted at read time)

| artefact | sha256 |
|---|---|
| `eval/gold/extraction/zh-pack/passages-zh.jsonl` (84 rows) | `ce69d773dc4ccb5547ef25e69dfb8d1758c257f16e1b3dd991ba61bc3bb900f3` |
| `eval/gold/extraction/zh-pack/alignment.jsonl` (84 rows) | `849283641e9f39c4731ff38e68842b2c1446dc22f8f22b84b6dab1ab45d2fa84` |
| `prompts/extractor/v1.3.md` (the incumbent arm) | `4e47504b2a07dbe5e97ecc3ded25f852ea1acc89d48855ef61bc880fa8c09141` |
| `prompts/extractor/v1.4.md` | `6b1e70849392a9b9890232fde04a13da8351073bba6e04d31db4903cb1e932e6` (content landed at Z9; it was a byte copy of v1.3 until then) |

## 4b. v1.4's clauses, and which of them B3-R1 declares a mover

Landed at Z9, in the ARM COPY only — `prompt.py` loads `v1.md` and nothing else:

| clause | what it acts on |
|---|---|
| **ideographic text has no word spaces** — widen a 2–4 character quote to the whole clause (to 。 ; ： or a line break) or the whole table row before counting it as a quote | the DROP RATE's uniqueness half |
| **offsets are checked, not trusted; count in CHARACTERS** (one Han character, one fullwidth letter and one Latin letter each count as one) — and when unsure, still emit the quote exactly | **the DECLARED MOVER**: the drop rate's offset-accuracy half (B2 measured 2/327 literal offsets right under v1.3) |
| **the entity surface stays in Han**, unromanized and untranslated; `value_raw` stays verbatim; only `value_norm`, units and canonical tokens are English/SI | claim shape, not the census |
| **Chinese unit suffixes** (兆帕, 摄氏度, 千瓦) carry into `value_norm.unit` in SI form; Han numerals are still quantities | claim shape, not the census |

⚠ **No polarity-related clause is present**, and none may be added before the
OI-302/303/304 sitting rules (packet:
`eval/reports/session-94/w8-3/lane-Z/oi302/sitting-packet.md`). Items 5–8 of E9 W3.1 — the
flip pins — are NOT landed either: they assert a state that does not exist until the flip.

## 5. What this pre-registration does NOT do

It writes no `km.strata_gates` row and carries no trust instrument (D-IMPL-278 decision 1). It does
not pin the drop rate as a bar. It does not measure anything in W8-3: the arm is registered and the
rules are frozen; **the reading is W8-4 step 5**.

---

# 6. Rev 2 — the revision, by citation (session 102, W8-4 step 5 row 2)

Governing plan: `docs/plans/wave-8/w8-4-session-102-zh-rehearsal-plan.md` **Rev 5.1**
(main `f722f179`) §2.2, whose entry condition **E1** requires this revision before any leg.
⚠ The revision was authored against the plan at Rev 3 (`d56a6cd8`); **§2.2 is byte-identical
between the two** (`diff` of the section: empty), so nothing here was read from stale text —
the cite is updated rather than the content (Fable r1 MINOR-2). Nothing in §1–§5 above is edited;
each item below names the text it corrects and what replaces it. Every sha here was measured by
`sha256sum` at the revision commit, not copied from a document.

## 6.1 Frozen inputs, RE-PINNED (corrects §4)

⚠ **§4's row for `prompts/extractor/v1.4.md` pinned `6b1e7084…`, and that is STALE**: session 95
(`d388f9ca`, D-IMPL-300) added two polarity clauses to the ARM COPY after §4 was authored. The
values below are the files as they stand at this revision.

| artefact | sha256 at this revision | note |
|---|---|---|
| `eval/gold/extraction/zh-pack/passages-zh.jsonl` (84 rows) | `ce69d773dc4ccb5547ef25e69dfb8d1758c257f16e1b3dd991ba61bc3bb900f3` | UNCHANGED from §4 |
| `eval/gold/extraction/zh-pack/alignment.jsonl` (84 rows) | `849283641e9f39c4731ff38e68842b2c1446dc22f8f22b84b6dab1ab45d2fa84` | UNCHANGED from §4 |
| `prompts/extractor/v1.3.md` (the incumbent arm) | `4e47504b2a07dbe5e97ecc3ded25f852ea1acc89d48855ef61bc880fa8c09141` | UNCHANGED; byte-identical to the DEPLOYED `prompts/extractor/v1.md` |
| `prompts/extractor/v1.4.md` (the candidate arm) | `e643eeb50d249887718c5f816bd021832655fb63dc5d62fc337b5885c4804b1e` | **RE-PINNED** (§4 said `6b1e7084…`) |
| `prompts/extractor/v3-base.md` (known-worse pair, BETTER side) | `3d1b3ad30fab67624ff9830b98bcbc88a145ae800b80a33e38877c57c69b1805` | new at Rev 2, §6.5 |
| `prompts/extractor/v3-agg.md` (known-worse pair, WORSE side) | `811c774d6e8820af0cf6e79db7dde6d4912e42b29c68c5d0da4a96f6f55e1caf` | new at Rev 2, §6.5 |

**The zh pack is frozen BY SHA256, not by path.** §4's rows name `eval/gold/extraction/zh-pack/…`;
W8-4 row 4a MOVES `passages-zh.jsonl` into `eval/gold/extraction/` (and `alignment.jsonl` to
`eval/packs/zh-b3/`, beside this file). The identity re-asserted at read time is the **sha256**
above; the path is informational and MAY have moved by the time the leg runs.

**The measured file, not the named file.** The arm reaches the model through an OPTIONAL prompt
argument on the production path (`km-eval run --extractor-prompt <FILE>`), and the report header
records `extractor_prompt_file_sha256` — the arm file's OWN bytes — beside the rendered sha. The
leg asserts that header value equals the row above; a leg whose header disagrees is VOID.

**Two shas per prompt, and they are not the same number.** The renderer substitutes the chunk-tag
`language` value list and `.strip()`s, so the RENDERED system message's sha differs from the file's
sha by at least the trailing newline. The rows above are FILE shas. The rendered sha of the
deployed prompt is `km.claims.prompt.EXTRACTOR_PROMPT_SHA256`.

## 6.2 §4b's polarity sentence is STRUCK (corrects §4b)

§4b ends with, verbatim:

> ⚠ **No polarity-related clause is present**, and none may be added before the
> OI-302/303/304 sitting rules (packet:
> `eval/reports/session-94/w8-3/lane-Z/oi302/sitting-packet.md`).

**That sentence is STRUCK.** The sitting ruled (D-IMPL-300, session 95) and the two clauses landed
in the arm copy at `d388f9ca`. `v1.4.md` at this revision carries SIX clauses over `v1.3.md` — the
four §4b already lists, plus:

| clause (v1.4 only) | what it acts on |
|---|---|
| **a negated predicate with a determinate truth value is ONE claim, not two** — `value_type "boolean"`, `value_norm "false"`, `polarity "negates"`; never a boolean claim AND a text twin of the same span; never flatten a hedge or a scoped finding to a bare boolean false | the boolean/text TWIN class (OI-302) — claim shape, and the B3-R2 report-only reading; it is NOT a declared mover of the drop rate |
| **the value field carries what the source asserts** — `value_raw` is never a bare `no`/`not`/`не`/`нет` unless the attribute NAMES what is denied; otherwise emit nothing for that span | the BARE-NEGATION class (OI-303) — claim shape and abstention; it can move `n_pred`, hence precision, on EN/RU as well as zh |

**Consequence, stated before any number:** v1.4 is no longer a zh-only delta. The second clause can
change what the arm emits on RU/EN, which is precisely why B3-G2 (§6.4) is a per-stratum
no-regression rule on the EN/RU pack and not a formality.

## 6.3 Which bars are GATED (new; E1 (iii), OI-386)

`km-eval run` prints PASS/FAIL for every bar in the config whether or not this document gates it,
so the gated set is what this section says it is.

| rule | status | read on |
|---|---|---|
| **B3-ZT-1** — byte-exact grounding | **ZERO-TOLERANCE, GATED**, unchanged from §2 | every arm, every pack |
| **B3-G1** — v1.4's zh `f1` exceeds v1.3's by more than the band | **GATED** | the 84-row zh pack, suite aggregate |
| **B3-G2** — RU/EN no-regression, per stratum + suite `link_precision` | **GATED** | the 392-item pre-zh pack |
| **B3-R1** — the location-source census | **REPORT-ONLY** (§2) | every arm |
| **B3-R2** — the OI-430 target cases (52 frozen OI-302 ids + 3 OI-303 defects) | **REPORT-ONLY**; an in-sample class the lexicon was trimmed against | v1.3 vs v1.4 |
| every other bar `km-eval` prints (`extraction_f1_min`, `modality_accuracy_min`, `link_precision_min`, the saturation set, the membership bars) | **NOT gated by this document** | — |

**No leg in this pre-registration runs with `--write-gates`.** A demonstration never moves a gate row.

**A bar that cannot fire is recorded REPORT-ONLY, not as a NO-GO** (§6.4's band rule). That
disposition is pre-committed here, before any number exists.

## 6.4 B3-G1 and B3-G2, with the band, the floor and the population (new)

Both bands are computed by ONE committed script, **`scripts/session-102/b3_band.py`**, writing
`eval/reports/session-102/zh-rehearsal/b3/band.json`. Every figure quoted from a leg is quoted
from that file BY KEY.

**B3-G1 (zh effect).** v1.4's zh `f1` on the 84-row pack must exceed v1.3's by more than
`band = max(|f1(v1.3 r1) − f1(v1.3 r2)|, 1/84)`, where the two replicates are run on the SAME
serve and the SAME pack under the OI-69 protocol, cache-busted. The reference is the MEAN of the
two replicates. `1/84 = 0.0119` is the pack's own per-row granularity and a band below it is READ
AS it — two replicates are one draw of the noise, so this is a reading discipline, not a noise
model. **If the band is not strictly smaller than the observed delta the bar CANNOT FIRE and the
leg is report-only.** The reading is recall-and-span: the pack is 84 one-claim rows with **0 %
negatives** against the EN gold's 13 %, so it cannot read precision on abstention at all.

**B3-G2 (RU/EN no-regression)**, on the 392-item pre-zh pack — `content_hash`
`8267ae902f6a736b4980e69be863a3e3f807cc3e649dfa141da09ac608da6808`, item_count 392, **15 strata**,
`techdoc/en` 108 … `techdoc/mixed` **4**:

> Under v1.4, **no stratum's `f1` or `modality_accuracy` that was PASSING its configured gate
> threshold under v1.3 falls below that threshold**, and **no stratum's value drops by more than
> that stratum's OWN band**; **suite `link_precision` likewise**. Without `--write-gates`.

- **the band is PER STRATUM**, from **two v1.3 replicates on THIS pack** (not the zh pack's band —
  a reading must be computed over the population it is about), floored at that stratum's own `1/n`
  from the pack manifest: `techdoc/en` 0.0093 … `techdoc/mixed` **0.2500**;
- **a stratum whose own band exceeds its delta is REPORT-ONLY FOR THAT STRATUM**, not a pass. A
  four-item stratum will almost always read report-only; that is the honest outcome;
- **suite `link_precision`** — reference: the CONTEMPORANEOUS v1.3 legs on this pack and serve,
  **never** `km.toml`'s `link_precision_min` 0.333 (a Wave-4 synthetic number, not a reading of
  this pack); band: `|lp(r1) − lp(r2)|`; floor: **`1/n_pred`**, `n_pred` being the PREDICTED
  relation count read by key from each report's `scores.details.relations_pred` (not `1/392`, not
  `1/19`); population: **19 gold relations across 19 items** — the bar is **no-further-drop** and
  is weak by construction at that n, and `b3_band.py` prints `n_pred` per arm beside it so the
  weakness is visible wherever the number is quoted.

## 6.5 The known-worse pair, NAMED with its direction (new; construct validity (d))

A criterion must be shown to separate a known-better from a known-worse case. **No third
unregistered arm is run**; separation is demonstrated on the RU/EN pack with a pair drawn from the
INERT prompt records under `prompts/extractor/` (no code path loads any of them):

- **BETTER: `v3-base.md`** (`3d1b3ad3…`) · **WORSE: `v3-agg.md`** (`811c774d…`).
- **Direction, fixed before any score:** session 10's extractor A/B ruled `v3-agg` a formal
  **NO-GO** against `v3-base`. `v3-agg` is therefore the worse side, and it is named here so
  "worse" can never be chosen after the fact.
- **Why this pair:** an executed pairwise diff over the six inert records (plan Q30) found it is
  the ONLY one-clause pair — 3 changed lines; every other pair is 25–264. The pre-flip v1 blob,
  the one pair with a measured direction on RU/EN, is **not on disk** (`v1.md` was rewritten in
  place and today equals `v1.3.md`).
- **Schema compatibility is part of the E4 live rehearsal.** A v3-family envelope the extractor's
  schema validation rejects would "separate" the arms on DROPS rather than prompt quality — a
  criterion measuring the harness, not the thing. If the rehearsal shows drops rather than scores,
  the pair is REJECTED and (d) is unmet.
- **If the worse file does not score strictly below the better on this scorer, `f1` does not
  separate prompts and BOTH B3-G1 and B3-G2 become report-only.**
- If the pre-flip v1 blob is used instead, it is recovered from git into a throwaway arm directory
  and its sha recorded; it is NEVER restored to `prompts/extractor/`.

## 6.6 The runs (new; fixes the replicate count)

Six scored legs, all `--adapter live` with the report header's `adapter.kind` asserted, all
WITHOUT `--write-gates`, all fanned out through the dispatcher (`--fanout-k 16`), each preceded by
the E4 live rehearsal and each asserting the serving fingerprint equal:

| # | pack | arm | purpose |
|---|---|---|---|
| 1 | zh 84 (sha `ce69d773…`, loaded through the E6 throwaway `--gold` root) | v1.3 r1 | B3-G1 band |
| 2 | zh 84 | v1.3 r2 | B3-G1 band |
| 3 | zh 84 | v1.4 | B3-G1 effect |
| 4 | en/ru 392 (`content_hash 8267ae90…`) | v1.3 r1 | B3-G2 per-stratum band |
| 5 | en/ru 392 | v1.3 r2 | B3-G2 per-stratum band |
| 6 | en/ru 392 | v1.4 | B3-G2 no-regression |

plus the (d) separation pair (`v3-base`, `v3-agg`) on the 392 pack, which is a construct
demonstration and not one of the six.

**The readout's runline, with its bars named** (Fable r1 MINOR-5) — the per-stratum thresholds are
READ from the live `km.toml [gates]` by `b3_band.py`'s `gate_thresholds()`, never copied into the
script, and `band.json` records both the values used and any override:

```
python scripts/session-102/b3_band.py \
    --replicate <v1.3 r1 report>.json --replicate <v1.3 r2 report>.json \
    --arm <v1.4 report>.json --manifest <pack>/extraction/manifest.json \
    --km-toml km.toml \
    --out eval/reports/session-102/zh-rehearsal/b3/band.json
#   --gate-f1 / --gate-modality-accuracy override a bar for a reading taken against a
#   deliberately different one; unused here, and their absence is itself recorded
#   (`inputs.gate_overrides = {}`).
```

**The zh pack is loaded before row 4a promotes it** via a throwaway `--gold` root holding
`passages-zh.jsonl` ALONE beside a copy of the extraction manifest, rebuilt with
`km-eval hash --suite extraction --gold <root> --write` (84 items,
`content_hash 148ac5b99980b4a54ce27228e2b4e82841f5794ae207aa685c8563dafa74a961`). Recipe and
executed output: `scripts/session-102/e6_zh_gold_root.sh`,
`eval/reports/session-102/zh-rehearsal/b3/e6-root.txt`. `km-eval validate` is NOT a gate on that
root: it is zh-only and reports 19 per-cell floor violations by design. The root is never
committed and never becomes the suite.

## 6.7 Cites in §1 that DECAYED, corrected in place (records)

`src/km/claims/extract.py` moved by +22 lines between session 94 and this revision, so five of
§1's line cites no longer resolved (two of them loudly, under
`python scripts/w8-3/cite_lint.py`). They are corrected IN PLACE — a pointer is not a record —
and the correction is stated here: `_stage_claim` 1338 → **1360**; its offset comparison 1372 →
**1400**; `_locate_quote` 1208 → **1230**; the sibling re-attribution caller 1316 → **1338**;
`ground_claim` 1434 → **1456**. Nothing §1 ASSERTS changed; the functions and their behaviour are
as measured in session 94.

## 6.8 Two of plan §2.2 B3-G1 (c)'s readings are STRUCK — not computable (Fable r1 MAJOR-1)

Plan §2.2 B3-G1 (c) pre-commits, in advance of any number, that the band script also prints

> (i) the PER-ROW FLIP COUNT between the replicates — rows scored 1 in one and 0 in the other —
> as the OI-69 reading the band is read against

and, in the same paragraph, "the count of rows where both replicates scored 0 (the unreachable-
ceiling set)".

**Both are STRUCK by this revision, by citation.** Neither is computable from what the six legs
produce: a `km-eval` report carries SUITE and PER-STRATUM metrics only — `scores.metrics`,
`scores.strata[].metrics`, `scores.details` — and `_predictions`' per-item results are never
persisted anywhere. There is no per-row score in the frozen outputs to flip or to count, so
`scripts/session-102/b3_band.py` does not compute them and no reading in §6.4 depends on them.

**What this changes about the criterion: nothing that was ever readable.** §6.4 already reads the
band against the pack's own per-row granularity floor — `band = max(|f1(r1) − f1(r2)|, 1/84)` for
B3-G1, and that stratum's own `1/n` for B3-G2 — and the floor is what stops a near-zero band from
letting the bar fire on noise. The struck readings were a SECOND view of the same noise, not an
input to any verdict. The bar's construct validity therefore rests on the floor alone, which is
computed, pre-registered and printed by key in `band.json`.

**Deliberately NOT done:** a per-item prediction dump is not added to the legs. It would be a new
report-only writer landing between the pre-registration and the measurement, on the plane's own
critical path, and D-IMPL-191 is explicit that a behavioural delta entering an unrepeatable
measurement must first be shown offline on frozen fixtures. An honest strike is the cheaper and
more truthful act; if the flip count is wanted later it is authored, reviewed and pinned as its own
report-only instrument, on its own pack, and never inside this leg.

---

# 7. Rev 3 — the v1.4 CLAUSE ABLATION, by citation (session 102, W8-4 step 5 row 2, lane ZA-2A)

**Authority.** Owner ruling **D-IMPL-309** (2026-09-22, commit `d4f8d1d1`): v1.3 STAYS the §G
prompt, and the ablation is BOUGHT to understand *why* v1.4 regressed RU/EN. This section is a
revision **by citation** — nothing in §1–§6 is edited. It is written, reviewed and PINNED **before
any ablation number exists**; §4a of `eval/reports/session-102/zh-rehearsal/b3/legs/README.md`
("CANNOT support … any PER-CLAUSE attribution of the RU/EN drop … a per-clause ablation is a NEW
arm file, a **PREREG Rev 3** naming the ablation and its direction before any number") is the
condition this section discharges.

## 7.1 The ablation is REPORT-ONLY

**No bar, no gate, no verdict token beyond the ones `scripts/session-102/b3_band.py` prints of its
own accord.** It writes no `km.strata_gates` row, carries no trust instrument (D-IMPL-278 decision
1: a diagnostic is not a gate), runs no leg with `--write-gates`, and moves nothing about §G — the
§G prompt is already ruled. B3-ZT-1, B3-G1 and B3-G2 are **not re-read** here and are not affected
by anything in §7: their populations, arms and dispositions stand exactly as §6 pinned them and as
`legs/README.md` §4 recorded them.

## 7.2 The six clauses, numbered

v1.4 adds **six** clause blocks over v1.3 and **modifies or removes nothing** — the executed
`diff -u prompts/extractor/v1.3.md prompts/extractor/v1.4.md` carries only `+` lines, and
`eval/packs/zh-b3/ablation/ARMS.md`'s **closure check** proves it by computation: deleting all six
blocks from `v1.4.md` reproduces `v1.3.md`'s sha256 byte for byte. "Reverting a clause to v1.3's
text" is therefore exactly "deleting that block", and "adding one clause to v1.3" is exactly
"inserting that block at its anchor".

| id | v1.4 lines | clause | provenance | §4b/§6.2 row |
|---|---|---|---|---|
| **c1** | 33–38 | ideographic text has no word spaces — widen a 2–4 character Han quote to the whole clause (to 。 ; ： or a line break) or the whole table row | Z9 | §4b row 1 (drop rate, uniqueness half) |
| **c2** | 39–43 | `char_start/char_end` ARE CHECKED, not trusted; count offsets in CHARACTERS | Z9 | §4b row 2 — **B3-R1's declared mover** |
| **c3** | 49–52 | the Chinese entity surface stays in Han, unromanized and untranslated; `value_raw` verbatim | Z9 | §4b row 3 (claim shape) |
| **c4** | 53–56 | Chinese unit suffixes (兆帕, 摄氏度, 千瓦) carry into `value_norm.unit` in SI; Han numerals are quantities | Z9 | §4b row 4 (claim shape) |
| **c5** | 88–94 | a negated predicate with a determinate truth value is ONE claim, not two (never a boolean + a text twin; never flatten a hedge or a scope) | session 95 `d388f9ca`, D-IMPL-300 | §6.2 row 1 (OI-302) |
| **c6** | 95–100 | the value field carries what the source asserts — `value_raw` is never a bare `no`/`not`/`не`/`нет` unless the attribute names what is denied; otherwise emit nothing | session 95 `d388f9ca`, D-IMPL-300 | §6.2 row 2 (OI-303) — **§6.2's pre-named RU/EN mover** |

## 7.3 The arms, by sha

Twelve arm files under `eval/packs/zh-b3/ablation/` — **a SUBTRACT ladder and an ADD ladder**,
never under `prompts/extractor/` (they are pack artefacts, not deployable prompts; the deployed
`prompts/extractor/v1.md`, `EXTRACTOR_VERSION` and `src/km` are untouched by this lane). Generated
by the committed `eval/packs/zh-b3/ablation/gen-arms.py`; every file's sha256, its unified diff
against its base and the computed assertion that **the diff touches ONLY the named clause** are in
`eval/packs/zh-b3/ablation/ARMS.md` (ALL 12 CLAUSE-EXACT: `True`).

**Order of execution, fixed here: `v14-minus-c6` FIRST** (the owner's ruling names the bare-negation
clause first), then the rest of the subtract ladder c1…c5, then the add ladder c1…c6.

| # | arm file | sha256 (FILE) | rendered sha256 |
|---|---|---|---|
| 1 | `v14-minus-c6.md` | `a0a9ca1ce72aafcc5db5e4e13533eb54138e30cdaa6b6bb400ef2bc8ce611cf0` | `2717aec81b345b2e…` |
| 2 | `v14-minus-c1.md` | `ee4a06cd27ed7d3044cb68be51cbe5560213d5d7b0e095e1e5c911e35f19834b` | `0a43b0bcdd29b7f8…` |
| 3 | `v14-minus-c2.md` | `7d961694337551aaa83b2d5bb2e5d032111d58577ba1a46b659691a933c04cca` | `ce4ca2653dd435f7…` |
| 4 | `v14-minus-c3.md` | `691878c6c049b199007f1ba51f14f9016cb79f8708137912f1d31a7fbcfee9c1` | `4f6a60d435025458…` |
| 5 | `v14-minus-c4.md` | `2f1b8bbd6f0a046fe41bca7ad18f2178c33bde5d1ec5536c55bd0a08ecf544c3` | `efb9ebd463c552f0…` |
| 6 | `v14-minus-c5.md` | `b2841c19971bcaaee228a588ec05810ed36429a5b9037d5e2489c2e6c1c3287f` | `e26f944bbff06a9c…` |
| 7 | `v13-plus-c6.md` | `1c8a9bc79b754eee903993b4cc4f018e3776c8e48bf1ce7fe54bfe85456b689a` | `0c99328afe2de624…` |
| 8 | `v13-plus-c1.md` | `03220f49c63116fe164ce0437b9ef604a18f002c457ebbf51a2e47b272c1a364` | `dbfffc3af636a412…` |
| 9 | `v13-plus-c2.md` | `2df86a3377747aaa1035317a699b18f8e24a46e7708e330e20e0c859424a182b` | `4c28c7e45587ff39…` |
| 10 | `v13-plus-c3.md` | `eeeba754c80cde5541cf913407ef42e71356875d0149ce7e1fab75764c579ec1` | `a5f1c883570cc306…` |
| 11 | `v13-plus-c4.md` | `04bd70873abda0fb6841d4256ed4c801f2237883dcc51b6fc25ccebbb5d8dc73` | `97b3a110161d55d8…` |
| 12 | `v13-plus-c5.md` | `93c3d0136d736002573bdabc626303cff093067dac18ba12cc547ba664df4562` | `0a605ad03fc4fca0…` |

The FILE sha is what each leg's header key `extractor_prompt_file_sha256` must equal — a leg whose
header disagrees is VOID (§6.1's rule, applied unchanged). The rendered sha is recorded because
§6.1 says the two differ; it is not an assertion target. Cross-check on the renderer: v1.4 renders
to `25730abeb73f069e…`, the value the session-102 `enru-v14` leg header stamped.

## 7.4 The population, the reference and the runline

**Population: the 392-item RU/EN pack ONLY** (`content_hash
8267ae902f6a736b4980e69be863a3e3f807cc3e649dfa141da09ac608da6808`, `item_count 392`,
`--gold eval/gold`). The zh pack is NOT re-run: the regression to be explained is the RU/EN one,
and §4a records that the zh reading cannot carry an effect of this size anyway.

**Reference: the SAME two v1.3 replicates already measured** —
`eval/reports/session-102/zh-rehearsal/b3/legs/runs/enru-v13-r1.json` and
`enru-v13-r2.json` — reused, not re-run, exactly as `legs/README.md` §4a permits **"ONLY while the
serve fingerprint (`…-tp2-a78b7c90`) and the extraction-path code are unchanged"**. And the
comparison target is the already-measured `enru-v14.json` leg (suite `f1` 0.485207), also reused.

Each arm is ONE leg, the same shape as the legs' stamped driver:

```
km-eval run --suite extraction --gold eval/gold --adapter live \
    --prereg eval/packs/zh-b3/PREREG-b3-zh.md --fanout-k 16 \
    --extractor-prompt eval/packs/zh-b3/ablation/<arm>.md \
    --out <run root>/<arm>.json
```

with, per leg and asserted BY KEY before any number is cited: `adapter.kind == "live"`,
`prereg_verified is True`, `prereg_pinned_tag` = Rev 3's pin tag, `extractor_prompt_file_sha256` =
§7.3's row, `gold_manifest.content_hash == 8267ae90…`, `gold_manifest.item_count == 392`, a serve
probe `ok` with `arithmetic.answer == "8919"` and `system_fingerprint` EQUAL to
`vllm-0.29.1rc1.dev452+g3df4ae153.d20260921-tp2-a78b7c90`, and `OBSERVED max in flight > 1` in the
leg log (OI-390). No `--write-gates` on any leg. The live claims adapter opens no database
connection and busts the gateway cache per call (OI-57).

Per arm, the band readout is `scripts/session-102/b3_band.py` run unchanged, against the SAME two
replicates:

```
python scripts/session-102/b3_band.py \
    --replicate .../runs/enru-v13-r1.json/<report>.json \
    --replicate .../runs/enru-v13-r2.json/<report>.json \
    --arm <arm report>.json --manifest eval/gold/extraction/manifest.json \
    --km-toml km.toml --out .../ablation/band-<arm>.json
```

`--gate-f1` / `--gate-modality-accuracy` are **unused** (`inputs.gate_overrides = {}` in every
output, as in §6.6).

## 7.5 The reading (named before any number)

Per arm, quoted BY KEY from the arm's own report JSON and its `band-<arm>.json`:

1. suite `scores.metrics.f1`, `precision`, `recall`, and `pred_claims`;
2. the **nine regressed stratum-metric rows** of `legs/README.md` §4 — `chat/ru` f1, `contract/ru`
   f1, `email/ru` f1, `paper/ru` f1, `paper/ru` modality_accuracy, `techdoc/en` f1, `techdoc/en`
   modality_accuracy, `techdoc/mixed` f1, `techdoc/ru` f1 — each with the arm's value, its `delta`
   against the replicate MEAN, that stratum's own `band`, and `b3_band.py`'s own
   `no_regression` / `no_regression_why` strings;
3. the band and floor `b3_band.py` computes, unchanged from §6.4's definitions.

Walls, in-flight counts and every other bar `km-eval` prints are **report-only** and are not a
reading (OI-386).

## 7.6 The pre-committed interpretation rule

Let **Δ = f1(v1.3 reference mean) − f1(v1.4)** be the suite-`f1` regression to be explained
(a POSITIVE number; from `band-enru.json` by key, reference `0.535486…`, arm `0.485207`, so
Δ ≈ `0.050279`, pinned here from the already-frozen readout rather than recomputed later).

**A clause `ck` EXPLAINS the regression iff BOTH hold:**

- **subtract:** `f1(v14-minus-ck) − f1(v1.4) ≥ Δ/2` — removing it from v1.4 recovers at least half
  the suite-`f1` delta; **and**
- **add:** `f1(v1.3 reference mean) − f1(v13-plus-ck) ≥ Δ/2` — adding it alone to v1.3 loses at
  least half the suite-`f1` delta.

**Anything else is recorded as "NOT EXPLAINED BY ONE CLAUSE."** In particular: an arm that clears
one branch and not the other is *not* an explanation; two clauses that each clear both branches are
*not* an additive decomposition and are recorded as "more than one clause clears the rule, so the
effect is not separable by this ladder"; and no arm ordering, no rank and no "closest" arm is a
verdict.

**Stated in advance because it bounds what this instrument can say:** each arm is ONE draw. The
only noise reading available is the v1.3 replicates' band on this pack (suite `f1` `band 0.0098`,
`band_raw 0.0098`, floor `1/392 = 0.0026`), which is **borrowed** — no arm's own replicate noise is
measured, and the Δ/2 threshold (`0.025140`, half of the keyed `delta` `-0.050279…`) is `2.553 ×` that band, chosen so a single clause must
move f1 by well outside one draw of the incumbent's noise before it is named. The rule is a
**reporting convention pinned before the numbers**, not a significance test, and the ablation
remains report-only whatever it returns.

## 7.7 The validity condition (checked, and recorded)

The reused reference is valid only while the serve and the extraction path are unchanged. Both
were CHECKED at authoring time, not assumed:

```
$ git diff --stat e51149c6 HEAD -- src/km/claims/extract.py src/km/claims/prompt.py src/km/evalx/
   (empty)
```

— i.e. the extraction path is byte-identical between the checkout that produced the last legs
(`e51149c6`, `legs/README.md` §3a) and this revision's HEAD `d4f8d1d1`. The serve fingerprint is
re-asserted EQUAL to `vllm-0.29.1rc1.dev452+g3df4ae153.d20260921-tp2-a78b7c90` by a probe **before
the first ablation leg**, and by a per-leg probe thereafter; the same `git diff --stat` is
re-executed and recorded at the ablation's own tip. **If either check fails, the reused replicates
are VOID and the ablation does not run against them** — it is re-planned, not patched.

## 7.8 What Rev 3 deliberately does NOT do

It adds no writer to the plane's critical path (D-IMPL-191) — no per-claim dump, no new counter;
§6.8's strikes stand and B3-R1/B3-R2 remain unread. It does not re-open §G: v1.3 is the §G prompt
by owner ruling and no ablation result changes that. It does not test clause INTERACTIONS: with six
clauses the interaction lattice is 64 arms, and twelve legs read the two one-clause margins only —
a clause that matters only in combination is invisible to this ladder, and that is a stated
limitation, not a finding. It does not read zh. It does not run `--write-gates`, touch `km`,
touch `km.toml`, or touch document `4a68b66f-5875-4e81-8d13-609b39f9e0b5`.
