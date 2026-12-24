# PREREG — a COMPOSITION-MATCHED control for the language spot check (OI-379, absorbing OI-342 (a)/(b))

**Pre-registered 2026-09-17 (session 92, W8-3 lane S), in its OWN commit, BEFORE any census output
or re-score exists.** That ordering is the instrument: a band chosen after the numbers are seen is
not a pre-registration whatever it is called. The enforcement is not `git log` alone — **every
census and re-score output embeds `prereg_sha256`, the sha256 of this file, and a test asserts it
equals the file at HEAD** (round-2 R2-3; the surge precedent, where the rubric's sha IS the
instrument).

**Report-only.** Nothing here writes a `km.strata_gates` row, moves `[languages].spot_check_recall_only_delta`,
or changes any language's tier. German's tier is **unchanged whatever the re-score reads**.

---

## 1. The question

`recall_floor` is compared against a control matched on `source_type` and resampled to the
sample's `chunks.kind` mix (`lang_spot_check._match_kind_mix`). OI-379: that is **not enough** to
make the reading about EXTRACTION. E-final measured **de 38.3 silver facts/chunk vs en 30.7** and
**2.21 claims per fact vs 3.00**, so pool size and claim density move the recall floor
independently of extraction quality.

## 2. The rule — `composition-matched-control-v1`

⚠ **CORRECTION, same day, BEFORE any target-side number existed — read this first.** As first
written, §2 said the CONTROL's own ratios must fall inside the band; since the band IS the control
pool's own 5–95 per-document spread, the control's aggregate reading sits inside it **by
construction**, and the rule could refuse only on pool size — a vacuous criterion. The corrected
rule is below: the band is still built from the **CONTROL pool alone** (so it is independent of
the target, which is what the ordering protects), and what must fall inside it is the **TARGET's**
composition — "is the thing being measured inside the range the control population actually
spans?". **This correction was made having run only `--en-spread-only`; no German number had been
computed when it was written**, and the commit order shows it (`git log`: this correction precedes
the first census output). Nothing else in this file changed.

A control pool QUALIFIES for a target cell when **both** of the TARGET's composition ratios fall
inside the band defined below (built from the control pool alone):

| ratio | definition |
|---|---|
| `facts_per_chunk` | silver facts of the cell ÷ chunks of the cell |
| `claims_per_fact` | pipeline claims on the cell's chunks ÷ silver facts of the cell |

**The band, fixed here before any number is read:** for each ratio, the qualifying interval is the
**5th to 95th percentile of the CONTROL pool's own PER-DOCUMENT values of that ratio** (the
linear-interpolation percentile over the control pool's documents). The band is therefore a
property of the **EN pool's own document-to-document spread** — its natural noise — and is
computed by `scripts/oi379/composition_census.py --en-spread-only`, a mode that reads the CONTROL
pool alone and **never reads the target (German) pool**. Round-1 MAJOR-3: the band-setting
principle must not be derivable from the pair whose qualification it decides.

**The degenerate case REFUSES.** If the control pool has **fewer than 5 documents** with the ratio
defined, no band is computed and the leg **REFUSES** — it writes nothing and reports
`no-qualifying-control-pool`. There is no fallback to "the `silver-matched-control-v1` precedent":
that rule has a POOL-SIZE floor, not a composition rule, and it has nothing to lend here.

**The refusal is the load-bearing part.** A spot check with no qualifying control produces **NO
READING** — never a pass. The absence of a FAIL row is not evidence a cell cleared the comparison
(CLAUDE.md invariant 5's own sentence, in the sibling instrument).

## 3. Construct validity, per band

### 3.1 `facts_per_chunk`

- **(a)** Moves with how much ASSERTABLE CONTENT a chunk carries — the property that makes recall
  comparable at all: a denominator of 38.3 facts/chunk and one of 30.7 are different tests.
- **(b)** Also moves with: the labelling lanes' thoroughness (a 2-of-3 blind merge), chunk SIZE
  (the chunker's packing), `chunks.kind` mix, and the document's genre.
- **(c)** Computed by `scripts/oi379/composition_census.py` from the FROZEN pools; the committed
  output records the EN per-document spread and the band it yields.
- **(d)** Separation: the band admits a target whose content density sits inside the control
  population's own range and excludes one that does not. The census records which, and if the band
  turns out to admit everything the honest reading is recorded as such — a criterion that cannot
  exclude is report-only, not a criterion (the E6 window-1 lesson).

### 3.2 `claims_per_fact`

- **(a)** Moves with how many claims the pipeline emits per assertable fact.
- **(b)** ⚠ **It is an EXTRACTION OUTPUT** (round-1 MINOR-9). Matching on it partially conditions
  away the very thing `recall_floor` is supposed to read: an arm that emits fewer claims has a
  lower `claims_per_fact` AND a lower recall, and matching on the first hides part of the second.
  It is included because OI-379 names both ratios, and it is **marked report-only for the δ
  re-derivation**: δ may not be re-derived on a control matched by the extractor's own output
  without that caveat printed beside it.
- **(c)** As above, from the frozen pools.
- **(d)** As above.

## 4. What the re-score may and may not do

- It is **`score`-shaped**: it produces a `scores.json`-shaped artefact and a `would_write` block
  that is **never handed to the writer**. `write_gate_rows` / `write_silver_gate_rows` /
  `--write-gates` are **not on its code path**, and a test asserts that over the driver's source.
- **`passing` is never split** (OI-265 / ruling R-2): a `spot_check%` PAIR is ONE cell verdict
  written to BOTH metric rows.
- **German's tier is unchanged** whatever the reading says. This lane demotes and promotes nothing.
- δ = 0.20 stays a **pre-registered CONVENTION** (D-IMPL-253) until a properly matched control
  re-derives it; any recommendation states which frozen numbers it used and in which order they
  were fixed.

## 5. If the refusal fires

If no control pool qualifies, the composition-matched re-measure of German **cannot be computed
from the frozen pools** and needs a FRESH composition-matched EN control, drawn from `km` and
labelled Fable-silver agent-side (three blind passes; no endpoint). That is a **separate
controller-dispatched labelling lane** (charter Rev 2.6, Q-2), and this lane writes its
pre-registration, rubric and brief so it is ready to dispatch. OI-379 (c) closes there or in W8-5.

## 6. Outputs bound to this pre-registration

Every one embeds `prereg_sha256`:

- `eval/reports/session-92/w8-3/lane-S/oi379-composition-census.json` (+ `.md`)
- `eval/reports/session-92/w8-3/lane-S/oi379-german-rescore.json` (the reading OR the refusal)

---

## 7. AMENDMENT, 2026-09-17 (same day) — which TARGET STATISTIC is compared against the band

**Filed because the Fable work review (round 1, MINOR-1) found a gap this file left open**, and it
is recorded rather than quietly closed.

§2 defines each ratio as *"silver facts of the cell ÷ chunks of the cell"* — a **cell AGGREGATE**
(the 38.3 / 2.21 OI-379 quotes). The correction above says "the TARGET's composition ratios must
fall inside the band". It does not say **which statistic of the target** is taken, and
`scripts/oi379/composition_census.py` compares the target's **per-document MEDIAN** — a statistic
this file never named, and one chosen in the SAME commit as the first output (`f49a02c4`), i.e.
**after the band already existed**. The sha binding cannot catch that: it pins the file, not that
the code matches the file.

**The amendment, stated plainly:**

1. **The target statistic is the per-document MEDIAN of each ratio.** It is the like-for-like
   comparison — the band is built from the control pool's PER-DOCUMENT values, so a per-document
   statistic of the target is what belongs inside it; a cell aggregate and a per-document median
   are different quantities and mixing them is the error this amendment exists to stop repeating.
2. **It was fixed AFTER the band existed** (`f49a02c4`), so it does not carry the ordering
   protection the band itself has. That is why it is written down here instead of being treated as
   an implementation detail.
3. **BOTH statistics are emitted** from now on — `target_side.per_document_median` and
   `target_side.aggregate`, and `qualifies` / `qualifies_aggregate` beside them — so no reader has
   to trust that the choice did not matter.
4. **On the frozen pack it does not matter, and the census proves it rather than asserting it.**
   German's per-document medians (28.65 / 2.32) and its cell aggregates (38.30 / 2.21) BOTH sit
   inside the band (3.75–90.63 / 1.03–13.30), so the qualification verdict — and therefore the
   re-measure and the δ recommendation — is unchanged either way. Had the two disagreed, the
   honest outcome would have been to record the disagreement and refuse to pick after the fact.

Everything else in this file is unchanged; the outputs are re-run against this file's new sha.
