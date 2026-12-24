# E6 model-stack validator — PRE-REGISTRATION

## Rev 5 (2026-09-04, session 69) — DEFECT NOTED in §1.2 rule 6's option-A mechanics (pre-pin, non-numeric)

The Fable pre-execution review (part 2) found that `scope --overlay-discovery` does NOT call the model and has no
`--out` flag: it post-processes an EXISTING `<arm>/scope/raw.jsonl` of a REGISTERED arm and writes
`<arm>/scope/overlay-discovery.json` beside it (`scope_probe.py`). The `--out <root>/discovery/<arm>/` text in
§1.2 rule 6 describes machinery that was never built, and a pre-pin candidate cannot register (exit 4). The
pre-registered REMEDY (no validator code changes): the candidate's discovery pass runs in a SEPARATE throwaway run
root `eval/reports/session-<N>/e6-discovery-<cand>/` under the pin-exempt label `incumbent` (tier0 → arm-register
with an attestation naming `discovery_for` and the served candidate weights → `scope --k 1` → `--overlay-discovery`);
the dispatcher identity block in that arm record is the truth about which weights were served, the label is a
harness workaround, that root's scores are never used, and it is never named in `baseline_run` or `--against`.
The incumbent's own key table is `scope --overlay-discovery --arm incumbent` in the real run root (legitimate:
registered, raw exists, pre-pin, and `overlay-discovery.json` is outside the exit-6 glob).

## Rev 4 (2026-09-04, session 69) — one window-1 candidate (D-IMPL-244)

`Qwen/Qwen3.8-Flash-Next-FP8` was WITHDRAWN by the owner (it does not fit the gpu-host host). Window 1 has ONE
extraction/claim-plane/OCR candidate, `qwen38-27b`. Every "each candidate" / "both candidates" below now
reads over a set of one: §1.2 rule 6's discovery pass is ONE serve, the Fable overlay judgement is over TWO
key sets, and §1.3's amended sequence (vii) re-serves one candidate — or, since the pin needs no incumbent
model time, the candidate's discovery serve and its real arm share one serve. Nothing numeric is pinned by
this revision.

## Rev 3 (2026-09-04, session 68) — the seven pre-execution rulings (D-IMPL-243) folded

Owner rulings taken one per message BEFORE pin day; each is recorded at the point of use below and tagged
`[D-IMPL-243 #n]`: #1 `km-generate` = one weights identity (§9 → option (a)); #2 both engines per candidate,
width 16 (§0); #3 temperature override carried on every serve (§2); #4 polarity merge rule (b) containment
when polarity + flag agree (§3.3); #5 anchor-scoped `uncertain` (§3.3); #6 overlay disposition (A) discovery
serve per candidate before the pin (§1.2 rule 6, §1.3); #7 model specifics at serve time (§2). Pin day's
sequence is amended in §1.3 accordingly. Nothing numeric is pinned by this revision.

## Rev 2 (2026-09-04, session 68) — the Fable review of Task 10, folded

Rev 1 stood; Rev 2 tightens it in place. The substantive changes, each stated where it belongs:
the freeze is **anchored in git** rather than in the run root (§0 item 9, §1.3 — the run root
could always be replaced, and replacing it laundered any bar edit); Tier 0 disqualification is
**enforced at `arm-register`** and withholds the verdict (§2); the metric each bound reads is
**part of the pin** and `[tier2]` carries L5-fix's field names (§4); the "partial probe is
non-evidential" rule binds **every leg, not only scope** (§0 item 5); the `[tier3]` bars **own**
the flags the census also emits (§5); the window-2 task leg is a **bound, not a presence check**
(§4, §6); §1.3 is now an eight-step checklist. No numeric bar was chosen here — the file still
ships unpinned.

## Rev 1 (2026-09-04, session 68) — written BEFORE any arm has been served

**Not one number in this document was read off a run.** The E6 tooling was built in session 68
against frozen packs and synthetic fixtures; no candidate model has been served, and the
incumbent baseline for serving window 1 does not yet exist. Every rule below therefore exists in
the only sense that matters: it was fixed before the measurement it governs.

**The numeric bars are NOT in this file.** They live in `eval/packs/model-validator/bars.toml`,
which is what the code reads; this document states the same rules in prose so a human can agree
to them, and names the procedure that pins them. **Where the two disagree, `bars.toml` governs
and the prose is the defect.** `bars.toml` ships with `[meta].pinned = false` and deliberately
inert placeholder values — an unpinned file must never be mistakable for a pinned one.

**Governing plan:** `docs/plans/evolution-2/e6-validator-build-plan.md` (Rev 5) Task 10.
**Spec:** `docs/plans/evolution-2/model-probe-and-validator-design.md` (Rev 2, ACCEPTED,
D-IMPL-241) — §1.5 (scope bars), §2.2–2.5 (the tiers), §2.6 (governance outputs).
**Shape borrowed from:** `eval/packs/model-validator/zh-scope/PREREG.md` and
`docs/plans/session-45/certification-attempt-2-preregistration.md`.

**What a verdict means.** `SWAP` is a RECOMMENDATION to the owner and nothing else — the
validator never flips anything (design §2.6). `HIGH` on the scope probe means "worth a full
validator run", never "swap" (design §1.4). The owner rules.

---

## 0. Standing rules that bind every arm

| Rule | How it is enforced |
|---|---|
| Nine LiteLLM stable names only; never vLLM directly (NFR-1) | every call goes through `km.common.llm.LLMClient`; the only direct reads are `GET <engine>/v1/models` and the dispatcher `GET /status` |
| Probe by FAMILY before planning against an alias | `probe_chat_family` / `probe_embed_family` / `probe_rerank_family`; a 404 from a chat probe of an embed alias is the caller's error |
| Cache-bust every gateway measurement (OI-57) | `extra_body={"cache": {"no-cache": true}}` on every route that takes one; embeddings carry no cache key and `cache_posture` records that per route |
| Dispatcher admission exactly as the pipeline does it (D-IMPL-217) | `LLMClient` self-admits via `/acquire` when `KM_DISPATCH_URL` is set; the ingestion-shaped probes REFUSE to run without it |
| Production extraction path, never a reimplementation | `km.claims.extract.extract_chunks` via `model_validator.common.extract_batch`, called as `adapters_live_claims.py:200-207` calls it |
| Byte parity is an INVALID gate (OI-69) | symmetry is a fraction of replicate PAIRS agreeing on a canonical scope SET; Tier-2 extraction identity is a Jaccard over assertion keys. No comparison hard-stops on a byte diff |
| Every number carries its trust label | `Fable-silver pack, synthetic-anchored` (scope), `Fable-silver pack (polarity)`, `synthetic, Fable-revalidated` (W2 suites), `Fable-silver (machine, real-corpus)`, `Fable-silver (machine, OCR)` |

**Pre-registered extraction call.** k = 3 replicates for the scope probe; batches of 4 chunks;
BASE schema (`scope_vocabulary_enforced=false`, `scope_vote_enabled=false`); window 65535;
`temperature=0.0`; read timeout 1900 s; symmetric 30720 output cap. Two PRE-REGISTERED
deviations from production, recorded in every `request_shape`: `known_attributes=[]` (cold
registry) and `reference_plane=False` (W2 textbook/paper anchors would be selective-mode in
production, `km.toml:844`).

**Cap-8 self-load, and what it under-approximates.** Pool width = 8 × (number of served extract
engines); all k × batches interleave in ONE pool so replicate 3 never runs at the tail's lower
concurrency. **Batch COMPOSITION is fixed across replicates**, while production's `_plan_batches`
rotates it per pass — so a PASS here under-approximates production co-residency. That sentence
is printed as `load_note` next to every cap-8 number and is repeated on the scorecard.

**Dispute rule (D-IMPL-226 / Fable F11).** Label-pass disagreements are EXCLUDED. `uncertain`
items leave the denominator. **A scoring dispute at run time resolves by EXCLUSION, never by
relabelling** — no label file may be edited after a measurement exists.

**Checkpointing.** Every probe writes `raw.jsonl` one flushed unit at a time BEFORE anything is
scored; a unit that raises becomes an `error` row, and `--resume` re-runs only missing/errored
units. `units_recorded` / `units_failed` are in every `scored.json`.

**Lane dry-run timings are NON-EVIDENTIAL.** Any timing produced while sibling lanes were
contending for the same engines is labelled so and is never a datum; **the controller's serial
re-run is the datum.** (L2 rule 13, L4 rule 13.)

**Serving contract (`[M11][N2]`).** A candidate is served under the SAME production aliases
(`km-extract-1` and/or `km-extract-2`; `km-ocr` for the OCR arm) with the weights swapped by the
owner's serving project. Then, and only then: every served engine answers `/v1/models` AND
production `km` is job-idle (0 queued/running — the restart drops in-flight tickets) →
`sudo systemctl restart km-dispatch.service`, which re-baselines the engine fingerprint. A swap
under a RUNNING dispatcher returns as `drift == "weights"` → permanent affinity pin +
`DISPATCH_ENGINE_MISMATCH`, which changes placement between arms and therefore changes the
measurement. `arm-register` REFUSES when placement ≠ `free` or when two served extract engines
carry different weights (exit 3). "One served extract engine, sibling DOWN" is an allowed
configuration (width 8).

**Identity and placement assertion.** The arm record captures `engine_identity` and `placement`
from the dispatcher at registration; Tier 0 reads them independently before registration; every
Tier-2 suite reads them before AND after. The scorecard compares `tier0.json`'s identity to the
arm record's and FLAGS a difference.

**What VOIDS a reading** (any one of these, and the number is not evidence):

1. **A bars sha mismatch** — `bars.toml` on disk no longer hashes to what the first candidate
   registered against. Exit 4.
2. **An overlay sha mismatch** — `oi144-scope/aliases-overlay.json` no longer hashes to
   `[meta].overlay_sha256`. The comparator is part of the pin. Exit 4.
3. **A mid-suite identity change** — engine identity differs between the before and after reads;
   the suite is stamped `voided: true` and its metric is treated as absent. So are
   `fence_present: false`, `timed_out: true` and `report_is_for_suite: false` (§4).
4. **A missing cache bust** on a gateway call.
5. **A PARTIAL or under-loaded leg** — `units_failed > 0`, `width`/`self_load_width` below
   8 × served engines, a non-empty `errors` list, `chunks_errored > 0`,
   `pages_scored < pages_requested`, `streams != width`, `streams_ok < streams`,
   `n_items_scored < n_items`, or a non-empty `excluded_items`. This is a rule about partial
   MEASUREMENT, not about one file: it binds the scope probe, gfail, polarity, realcorpus, OCR,
   stability and throughput alike (L2 rule 13, extended at the Fable review fold — before it,
   the rule was enforced for `scope/scored.json` only, so an OCR arm that scored 40 of 120
   requested pages went straight into a bar; the last three were added at the whole-change fold,
   where `streams_ok` and `excluded_items` were being written by the legs and read by nobody, so
   `per_stream_tps_min` was a minimum over the surviving streams and the stability Jaccard was
   an agreement over whatever items had not failed). The scorecard WITHHOLDS on any of them, in
   **tier 1 as well as tier 2**: tier 1 never blocks a swap, but "the candidate earned it" is
   not read off a partial probe either. **An ABSENT `units_failed` or `served_extract_engines`
   is also non-evidential**: silence about failures is not the absence of failures.
   **`units_failed` counts UNRESOLVED units only** (R8): a unit whose `--resume` retry succeeded
   is not a hole, and its original error row stays in `raw.jsonl` for ever.
   **`unusable_chunks` is the exception, and is a SYMMETRY rule, not a partiality one.** A
   realcorpus sample chunk with no `km.chunks` row or no canon file is unusable for EVERY arm,
   whatever model is served — it is a fact about the corpus, not about the candidate. Voiding a
   single arm on it punishes an arm for the corpus and can void the candidate while leaving the
   incumbent's number standing. The rule is: the two arms' `unusable_chunks` counts must be
   **EQUAL**; a difference VOIDS THE ROW (the arms scored different chunk sets), and an equal
   non-zero count voids nothing — the same shape as §3.1 item 5's arm-independent drop rule
   for gfail, which this generalises.
6. **A stamp violation** — a candidate file scored before its arm registered, an incumbent file
   scored after the pin (outside the one scope exemption), or a file stamped with a different
   arm/bars/overlay. Exit 4. A stamp with **no timezone** is likewise exit 4: every stamp rule
   is an ordering, and a naive datetime cannot be ordered against an aware one.
7. **A `batch_plan_sha256` or `k` mismatch** between arms, or against a `--against` / `--resume`
   target. Exit 4 (L2 rule 11). The ACROSS-ARMS check is the scorecard's: two arms that did not
   see the same batches in the same order, the same number of times, have symmetry numbers that
   are not on one scale.
8. **A DISQUALIFIED or missing Tier 0** — the serve was not in a measurable state, so nothing
   produced under it is evidence about the model. `arm-register` exits 3; the scorecard
   WITHHOLDS (§2).
9. **A broken git anchor on the pin** — a commit after the pin tag touching `bars.toml` or the
   overlay, either file dirty in the working tree, either read from a non-canonical path, or a
   candidate registered from a commit that does not descend from `[meta].pinned_commit`. Exit 4
   (§1.3).

**Empty denominators are `None`, never `0.0`** — in every tier (L4 rule 4). A rate over nothing
is not a rate, and `0.0` would read as perfection.

---

**`[D-IMPL-243 #2]` Topology ruled:** every window-1 candidate is served on BOTH extract engines (identical
weights on `km-extract-1` and `km-extract-2`; `arm-register` asserts it; self-load width 16). Mixed
incumbent/candidate engines are refused by the contract.

## 1. The scope probe (OI-144) — bars and the pin procedure

**Trust label:** `Fable-silver pack, synthetic-anchored`. The pack is authored evidence about
the SERVED MODEL, never about the corpus, and it never becomes a gate row.

### 1.1 The bars (values in `bars.toml [scope]`)

| bar | what it gates |
|---|---|
| `symmetry_metric` | **`symmetry_all_labels`** — the design-literal variant (§1.3 step 4, "for each expected fact"). The other variant, `symmetry` (a fact counts when at least one claim matched), is REPORTED beside it and **never gated**. (L2 rule 5.) |
| `symmetry_margin_over_incumbent` | HIGH requires `cand.<symmetry_metric> ≥ inc.<symmetry_metric> + margin` |
| `emission_recall_floor_high` | pooled, not per-family. **It is the symmetry bar's dependency, not an independent one:** `symmetry_all_labels` counts a replicate PAIR as agreeing when both replicates emitted the empty scope set, so a model that says nothing on every item scores symmetry 1.0. The recall floor is the only bar silence fails, and `bars.require_pinned` therefore REFUSES a pin with `emission_recall_floor_high <= 0`. Pinning the two together is a single decision about how much emission a HIGH rating requires. |
| `control_leakage_ceiling` | scope emission on control chunks |
| `anchor_delta_regression_bound` | a candidate that wins symmetry but regresses the W2 anchor beyond this is MODERATE at best |
| `directional_family_n` | per-family cells below this n are DIRECTIONAL ONLY and are labelled so on every scorecard |

**Ratings.** **HIGH** = the symmetry bar met, the pooled recall floor met, control leakage inside
the ceiling, and the anchor delta not below its bound. **MODERATE** = all of that except the
anchor (regressed beyond the bound, or unmeasured). **NONE** = the symmetry bar, the recall floor
or the leakage ceiling missed. A probe that is missing or NON-EVIDENTIAL yields **no rating at
all**: the scorecard WITHHOLDS rather than reporting a NONE the numbers cannot carry.

**Statistical honesty (design §1.5).** k=3 gives 3 replicate-pairs per fact; pooled over the
~150–250 expected triples the symmetry SE is ≈2–3 % and decision-grade. **Per-family cells below
n ≈ 10 are DIRECTIONAL ONLY** and are so labelled in every scorecard.

### 1.2 Scorer rules (pre-registered; folded from the L2 code review)

1. **R1 `ru-inflect` (inflection-tolerant matching for Cyrillic tokens).** `ru_stem(t)`: if `t`
   is solely Cyrillic, strip the LONGEST suffix in the closed committed set `RU_ENDINGS` (≤ 3
   chars) such that ≥ `MIN_STEM` (= 4) characters remain; otherwise return `t`. Two tokens are
   inflection-equivalent iff their stems are equal; two values are inflection-equal iff they hold
   the same NUMBER of tokens and every token pair, in order, is inflection-equivalent; a text
   CONTAINS a value by inflection iff some window of `len(tokens(value))` consecutive text tokens
   is inflection-equal to the value's tokens. Applied identically in `value_matches` (rule
   `inflection`), `value_grounding` and the symmetry set key. Tokens ≤ 4 chars never fold
   (`год`/`года`); non-strippable tails keep words apart (`город`/`горох`). An inflection-near
   value is GROUNDED (not a fabrication); `emission_precision_terms.fabricated_split` reports
   `{absent, inflection_near}` and `emission_precision_verbatim` is the un-tolerant reading for a
   reader who distrusts R1. *(Committed by the L2-fix fold, session 68; the reviewer's
   prefix-≥-max(4, len−2) suggestion was REJECTED on evidence — it fails `третий`/`третьем`.)*
   **Demonstration on the frozen pack (D-IMPL-191):** perfect claims → recall 1.0 / precision 1.0 /
   symmetry 1.0; replicate 3 scope-less → symmetry 0.3333; replay of the incumbent dry-run:
   precision 0.0645 → 0.9355 (all 27 "fabricated" were `ru-inflect` near-misses), recall 0.0 →
   0.0455 (sc-007 `вторая очередь` vs `второй очереди`).
2. The **`number` rule fires only** on number-only labels, or where the non-numeric tokens agree.
3. **`token-subset` refuses digit-bearing extra tokens**; multi-label ambiguity is a MISS (the
   exclusion rule, not a relabelling).
4. The **symmetry scope-set is deterministic** (union, or max-set with a total tiebreak) over ALL
   anchor-matching claims, and **values are NORMALISED (`norm_value`), never raw strings** —
   raw-string comparison would re-import the OI-69 byte-parity error.
5. The gated variant is **`symmetry_all_labels`**; the reported variant's "matched" definition is
   pinned as `claim_matches_label is not None`.
6. **Overlay disposition for candidate-only unmappable keys**: EITHER (A) an unscored
   vocabulary-discovery pass per candidate BEFORE the pin, OR (B) labels affected by ≥ N
   candidate unmappable keys are EXCLUDED from BOTH arms' denominators (dispute-by-exclusion) —
   **never relabelled**. `emission_precision` excludes unmappable-key values from both sides.

   ⚠ **Option A has a mechanical constraint and a scheduling one, both pre-registered here.**
   The discovery pass burns model time on the candidate's serve, and `arm-register` refuses
   (exit 6) an arm whose directory already carries a `raw.jsonl` — a probe that produced numbers
   before its arm record existed. So a discovery pass under option A **must write its
   `raw.jsonl` OUTSIDE the arm directory** (`--run-root <root> --out <root>/discovery/<arm>/`),
   or the candidate can never register. And **the choice between A and B is ruled BEFORE pin
   step 2**, because option A's output is the input to the overlay the pin freezes: choosing A
   after the overlay is frozen means either an unusable pass or a moved overlay, and the overlay
   does not move.
7. **A claim that hit a positive label is never a negative violation**; `negative_advisory` labels
   ARE scored into precision.
8. **Token cap** `len(claim tokens) ≤ len(label tokens) + 2` on both inexact rules.
9. **`anchor_alt` is an ALTERNATIVE anchor**; the 60 % coverage rule applies to the PRIMARY
   anchor only; labels nested inside `uncertain` anchors leave the denominator.
10. **`entity_surface` never substitutes for a scope key.**
11. **Batch plan**: stratum-homogeneous 4-batches by `(language, family)`, seed-0 order, fixed
    across replicates. `batch_plan_sha256` must match across arms and for `--against` /
    `--resume`; a mismatch is exit 4.
12. **Anchor leg**: replicate 0 is the headline, per-replicate values are reported, n = 10 claims
    ⇒ **DIRECTIONAL**; `anchor_delta` is valid only under an identical plan and overlay.
13. A `scored.json` with `units_failed > 0` or `width < 8 × served engines` is **NON-EVIDENTIAL**.

**`[D-IMPL-243 #6]` Rule 6 RULED → option (A), the discovery pass:** before the pin, each candidate is served
once for an UNSCORED `scope --overlay-discovery` run whose raw log lives OUTSIDE any arm directory (it would
otherwise trip `arm-register`'s exit 6); a Fable lane judges the incumbent's and both candidates' unmappable
key sets together (Rev 4: ONE candidate, TWO key sets — D-IMPL-244); ONE overlay is written, committed and its sha pinned; no scoring-time exclusion rule is
in force. A candidate that later emits a key absent from that overlay scores it as a MISS — that is the
pre-registered consequence of having had its discovery pass.

### 1.3 The pin-day checklist (executed by the controller at the D-IMPL-183 pre-execution review)

Order matters, the order is git-visible, and **the freeze is anchored in git rather than in the
run root**. That last point is the Fable review's blocker B1 and it is why the steps below are a
checklist rather than a paragraph. Before the fold, "edit a bar after the pin" cost nothing: the
sha the scorecard compares lives in `arms.json`, `arms.json` lives in the RUN ROOT, so a fresh
run root + a copied-in incumbent directory + two re-registrations made the edited file's sha
simply what the new record said. `pinned = true` never wavered. Anchoring the pin to an annotated
tag, canonical paths and a commit ancestry closes that, and every step below exists because one
of those checks needs it.

**Run this in order. Nothing later is safe if something earlier was skipped.**

1. **Run root.** The run root is `eval/reports/<session>/e6/` — INSIDE the repository.
   `arm-register` refuses a candidate whose run root is outside it (exit 4): `arms.json` is the
   sha freeze's record, and a record no commit can ever contain has no provenance. Dry-run roots
   under `/tmp` remain valid for the INCUMBENT only.
2. **The incumbent baseline completes** for serving window 1 (Tier 0 → scope → Tier 1 → Tier 2),
   and `git status` is clean before anything is written. **Rule 6 of §1.2 (option A vs option B
   for candidate-only unmappable keys) is RULED before the next step**, because option A's
   discovery pass is an input to the overlay this pin freezes.
3. **The overlay is populated** (Fable) and frozen. Record its sha.
4. **`max(scored_utc)` across every incumbent file is checked to be strictly BEFORE the
   `pinned_utc` about to be written**, comparing TZ-AWARE timestamps. A stamp with no timezone
   is exit 4, not a comparison.
5. **The numeric bars are chosen** and `[meta]` completed IN FULL:
   `pinned = true`, `pinned_utc` (RFC-3339, UTC-aware), `pinned_commit` = **the CURRENT `HEAD`,
   i.e. the PARENT of the commit about to be made** (which is how the field can exist before the
   commit it describes, instead of being decorative and circular), `pin_tag = "e6-pin-<window>"`,
   `baseline_run` = the incumbent's arm directory **spelled in full** (absolute, or repo-relative
   — a trailing `w1-ingestion/incumbent` is no longer accepted, because it is the tail of every
   run root's incumbent), `overlay_sha256`, `baseline_scope_raw_sha256` = the sha of the
   incumbent's `scope/raw.jsonl` AS IT IS NOW, and `deliberately_inert` naming every bar
   knowingly left at its shipped placeholder. `require_pinned` refuses a pin missing any of
   these, one still holding a shipped inert value, or `emission_recall_floor_high <= 0`.
6. **`scope --rescore --arm incumbent`** re-scores the incumbent's scope under the PINNED overlay
   — the one legitimate post-pin incumbent artefact (§0 item 6) — and the result is VERIFIED:
   its `overlay_sha256` equals the pin's, and its `raw_sha256` equals
   `[meta].baseline_scope_raw_sha256`.
7. **ONE commit** carries `bars.toml` + `aliases-overlay.json` + the run's `arms.json` + the
   re-scored file, and that commit is **annotated-tagged `e6-pin-<window>`** (`git tag -a`; a
   lightweight tag records no tagger, date or message and is refused). The tag is what makes the
   freeze survive a new run root. **Then PUSH the tag** (`git push origin e6-pin-<window>`):
   until it is pushed the anchor is a LOCAL, mutable ref that one person can re-point with
   `git tag -f`, and every check in §0 item 9 would be asked of the moved tag and pass.
   `check_git_freeze` verifies the tag object against `origin` and REFUSES an unpushed or
   diverged tag — an unreachable `origin` is a refusal too, because "I could not check" is not
   "it holds". The first candidate's arm record additionally freezes the tag OBJECT sha
   (`pin_tag_object`) and the scorecard re-compares it, so re-creating the tag on both sides
   after registration is caught as well.
   **Ordering inside the step:** the step-6 rescore happens BEFORE this commit, so the re-scored
   `scope/scored.json` is IN the pin commit. A rescore committed afterwards is a commit after
   the tag touching the run root, and it leaves the pin naming a baseline artefact the tagged
   tree does not contain.
8. **Only then may the FIRST candidate `arm-register`**, which writes `sha256(bars.toml)` and
   `sha256(overlay)` into its arm record, from the canonical paths only.

**After the tag, these are the standing rules for the rest of the campaign:**

- **Nothing in `bars.toml` or the overlay moves.** Not committed, not edited in the working tree
  — both are checked. A later candidate whose bars/overlay differ from the first candidate's is
  additionally exit 5.
- **No `--resume`, no re-run, and no re-registration of the incumbent.** A `scope --resume` after
  the pin buys new model time into the baseline; `baseline_scope_raw_sha256` is what detects it.
- **`arms.json` is committed after EVERY candidate registration**, so the record of what was
  measured against the pin is in the same history as the pin.
- **Never `--run-root` somewhere else**, and never `--bars` / `--overlay` at a non-canonical
  path. Both are exit 4, at registration and at the scorecard.

**A bar that turns out to be wrong is recorded as wrong against the reading it produced, and its
defect is filed.** It is not edited.

---


**Exact rule text as committed (L2-fix fold, session 68) — governs where the numbered rules above
are less specific:**
- **R2 `number`.** Fires iff the verbatim number tokens are non-empty and EQUAL **and** every
  non-numeric LABEL token is matched (exact or `ru-inflect`) by a non-numeric claim token.
  Separators are never unified (`10,5` ≠ `10.5`).
- **R3 `token-subset`.** Fires iff every label token is matched by a claim token, the claim carries
  ≤ `len(label tokens)+2` tokens, no EXTRA claim token carries a digit, and the claim value carries
  no `/` the label lacks.
- **R4 ambiguity.** A claim that HITS > 1 label on the same item scores no label's recall (it still
  contributes its scope to the symmetry set); counted as `counters.ambiguous_claims`.
- **R5 replicate scope SET.** UNION over ALL anchor-matching claims of
  `{(canonical key, scope_key(value))}`, `scope_key` = the `ru-inflect` stem tuple of the normalised
  value; ∅ when no claim anchor-matched. Order-independent, byte-independent.
- **R6 `symmetry` denominator.** Labels with `matched_by_label > 0` (some claim anchor-matched in
  ≥ 1 replicate), including ∅-scope matches. The BAR is `symmetry_all_labels`.
- **R7 uncertain.** A claim on an `uncertain` anchor leaves both sides of precision; a LABEL whose
  anchor is contained in an `uncertain` anchor leaves the recall/symmetry denominators
  (`n.labels_excluded_by_uncertain_anchor`; the frozen pack scores 142 of 147 labels).
- **R8 failed units.** An error row `r{r}/b{bb}` with NO successful row for the same unit drops that
  (replicate, batch) slot from every denominator for that batch's items; per-item majority becomes
  `ceil(present/2)`; `incomplete: true`. A resumed retry that succeeds is not a failed unit.
- **Batch plan row.** `raw.jsonl` carries a `kind:"plan"` row (`batch_plan_sha256`, `k`, `limit`,
  `n_batches`, `width`, `batch_size`); `--resume` exits 4 on mismatch or on a log with no plan row.
- **Overlay discovery.** `scope --overlay-discovery` scores nothing and writes
  `overlay-discovery.json` (per-key counts + examples) — the pin-day input for the overlay.

**`[D-IMPL-243 #6]` Amended sequence:** (i) incumbent baseline (every tier, run root under
`eval/reports/session-<N>/e6/`); (ii) candidate 1 served → `scope --overlay-discovery` (raw log outside any
arm dir) → candidate 2 served → same (Rev 4: candidate 2 WITHDRAWN, D-IMPL-244); (iii) Fable overlay judgement → `aliases-overlay.json` written; (iv)
`scope --rescore --arm incumbent`; (v) bars pinned (every section; `deliberately_inert` named;
`emission_recall_floor_high > 0`; `[tier2].min_decode_tps` = `throughput_abs_floor`;
`baseline_scope_raw_sha256`); (vi) ONE commit (bars + overlay + arms.json + rescored scope) + annotated tag
`e6-pin-w1-ingestion` + `git push origin --tags`; (vii) candidates re-served for their real arms, serially.

## 2. Tier 0 — serving sanity: disqualifiers vs advisories

**DISQUALIFYING** (the serve is not measurable; do not register the arm):

- **alias resolves** — each extraction alias answers on its own family.
- **identity** — the dispatcher sees ONE set of weights across the served extract engines AND
  `placement == "free"`. Affinity placement changes how documents are split between engines, so
  an arm measured under it is not comparable with one measured under free placement.
- **window** — `max_model_len == 65535` (the "not 65536" class) AND the calibrated landing call
  at prompt = window − 1 with `max_tokens 1` succeeds.
- **constrained decoding** — works through the production extraction path.
- **embeds untouched** — the swap did not displace `km-embed-text-ingestion` /
  `km-embed-visual-ingestion`.

**ADVISORY** (recorded, never disqualifying):

- **temperature pin** — inconclusive on empty outputs; **the owner's attestation of
  `--override-generation-config '{"temperature":0.0}'` is the record**, not this check.
- **throughput smoke** — solo and unloaded. **The Tier-2 loaded reading is the number.**
- **config_overlay** — `km.config` `extraction.*` rows must be 0 or recorded. This validator
  builds its config from `km.toml` only (`CONFIG_SOURCE = "toml-only"`) while production runs
  under `effective_config`; the difference is recorded in every `request_shape`.

Tier 0 runs BEFORE `arm-register` and is exempt from the arm stamp (F6): it is what decides
whether registering is sane at all — **and because it decides that, it is ENFORCED there.**
`arm-register` exits 3 when `tier0/tier0.json` is missing or carries a `disqualified` value, and
the scorecard WITHHOLDS on a disqualified arm. Before the Fable review fold a disqualification
stopped nothing: the arm registered, every tier ran, and the scorecard turned it into one line in
a `flags` list that no verdict rule reads, so a disqualified serve could render a SWAP. The one
relaxation is `--allow-undisqualified-skip`, which lets the INCUMBENT register in a dry run with
no tier-0 reading at all; it never applies to a candidate and never waives an actual
disqualification.

---

**`[D-IMPL-243 #3, #7]`** The owner carries `--override-generation-config '{"temperature": 0.0}'` on every
candidate serve (attestation `temperature_override: true`); the served name, quantization, `max_model_len`,
thinking-parser state and overrides are supplied AT SERVE TIME in the `arm-register` attestation JSON, and
Tier 0 verifies `max_model_len`, constrained decoding and the window landing live.

## 3. Tier 1 — defect probes and the benefit floors

Tier 1 is where a candidate EARNS a swap. **Tier 1 never blocks one on its own**: the scorecard
reports each arm against its `[tier1]` floor and the verdict does not read the result.

### 3.1 Grounding-failure / paraphrase probe (gfail)

1. **Headline = `fabricated_rate`** = (claims that FAILED production grounding AND whose quote is
   not present in the document canon under the ws/NFC/NFKC-insensitive presence test
   `classify_gfail.in_canon`) ÷ (staged + failed claims the arm emitted). A failed claim whose
   quote IS in canon is NOT in the numerator, whatever taxonomy class it carries: `classify_gfail`
   emits `not-in-canon` both for an absent quote and for a present-but-AMBIGUOUS one
   (`_locate_normalized` refuses a non-unique match), and only the first is a model defect. The two
   are reported separately as `not-in-canon(absent)` and `not-in-canon(in-canon,ambiguous)`.
   `unlocated_failure_rate` (all failed `not-in-canon`, both partitions) is reported for continuity
   and is explicitly NOT a paraphrase rate; **no bar may be set on it**. `staged_fabricated_claims`
   is expected 0 (non-zero means the two locators disagree). *(Wording committed by the L4-fix fold,
   session 68; the scorecard refuses to compare two arms whose headline NAMES differ.)*
2. **Denominator = staged + failed.** The numerator classes are FAILED claims only; staged claims
   contribute `staged_ambiguous_quotes` / `staged_by_class` for completeness only.
3. **`by_class` is the failure taxonomy over failed claims only.** `staged_by_class` is
   degenerate by construction (a staged claim grounded, so the located branch always fires) and
   is **never gated**.
4. **Empty denominators are `None`, never `0.0`** — this applies to every tier.
5. **Chunks dropped by `build_units`** (no offsets, no canon, or `slice != text`) LEAVE the
   denominator; the dropped count is reported per arm and **must be equal across arms**. This is
   the general rule for an **arm-independent drop**, and it is the rule the realcorpus leg's
   `unusable_chunks` follows too (§0 item 5, §4.4): the drop is caused by the corpus, not by the
   model, so it is scored by SYMMETRY — equal across arms, or the row is VOID — and never by
   voiding the single arm that reported it.
6. **`--offline-canon`**: canon = the chunk text, `char_start = 0`, ONE chunk per request, and
   cross-chunk quotes fold into not-in-canon. **Offline and DB runs are incomparable** and are
   never placed in the same column.
7. **Session-9's 0.0824 is HISTORICAL context only** (different corpus, model and harness) and is
   printed as such, never as a baseline.
8. **Batch composition** = silver-file order within document, size 4; k = 1; width = 8 × served;
   `known_attributes=[]`, `reference_plane=False`.

### 3.2 Over-collapse regression check

9. Collapse is a **DELTA report with no bar**. `binding_id_emissions` is per-claim; a binding-id
   kind outside `HARD_BINDING_KINDS` is a **FLAG**; year-veto pairs are a proxy over same-name
   groups. `[tier1].collapse_new_binding_kinds_max` is a flag threshold, not a benefit floor, and
   a collapse flag does not block a swap.


**Flags (L4-fix fold, session 68).** Two structural flags are reported beside the delta: a harvested
identifier kind outside `km.claims.hardid.HARD_BINDING_KINDS`, and `truncated_binding_ids` — a binding
identifier whose surface carries a year token the identifier lost because the year was attached by an
em-dash-family character the harvester's patterns do not accept (OI-284). Year tokens use the
production definition (`km.claims.decide.year_tokens`). `binding_id_emissions` is per-claim;
`surfaces_with_binding_id` is per-surface.
### 3.3 Polarity probe (OI-123)

10. Anchoring is via `anchor_matches`; **the FIRST anchoring claim in emission order is scored**.
    `polarity_ok = (claim.polarity == expected)`; `double_encoded = (polarity == "negates" and
    has_neg_token(value_raw))` — **label-blind**; `value_raw_ok = ((not has_neg_token) ==
    expected_value_raw_excludes_negation)`. **`anchor_rate` is reported beside both and is read
    FIRST**: an arm that anchors little has a rate over almost nothing.
11. **`uncertain` and one-sided labels leave the denominator** (D-IMPL-226) — and the two
    exclusions are scoped DIFFERENTLY, which the earlier wording ("uncertain **items**") hid.
    The MERGE rule is **anchor-scoped**: only the labels whose anchors overlap the flagged span
    are excluded (`pack_merge`, `labels-excluded.jsonl`). The DOWNSTREAM reader
    `pack_common.split_labels` is **item-scoped**: it drops an entire item that carries a
    non-empty `uncertain` block. The merge therefore writes the uncertain union only onto rows
    that ended with ZERO labels, so the two scopes cannot compound — carrying it onto an item
    that kept labels would have silently deleted three more survivors (polarity/manifest.md,
    observation 2). **Only `labels-final.jsonl` may score a measured run**, and the pack `shas`
    are frozen into `scored.json`.

**⚠ RULED 2026-09-04 (D-IMPL-243 #4 and #5) — the block below is the RECORD OF THE ASKS AS PUT, not an
open question; the ruling paragraph that follows it governs.** (Both were ruled before any arm was scored,
as required.) The asks were:

* **Ask 4 — the anchor-overlap relaxation.** 20 of the 31 merge exclusions are pairs in which
  both passes agree on polarity, on the flag and on the substance, and differ ONLY in how much
  of the sentence the anchor spans (pass B anchored the minimal predicate, pass A the
  subject-bearing clause). Accepting containment when polarity and flag agree would roughly
  double the yardstick — and is a **change to the pre-registered merge rule**, so it must be
  ruled BEFORE any arm is scored, never after a reading exists.
* **Ask 5 — scoring on a `negates`-only yardstick.** All 14 survivors are `negates` with
  `expected_value_raw_excludes_negation: true`, so the pack measures under-negation and
  double-encoding and **cannot detect over-negation** (an `affirms` fact emitted as `negates`).
  Whether a benefit floor may rest on a yardstick blind to one direction of the defect is the
  owner's call. Until it is made, every polarity row carries the fixed DIRECTIONAL note
  (`polarity_probe.DIRECTIONAL_NOTE`: n = 34 over 22 items under rule (b), 32 `negates` / 2 `affirms`,
  NOT an over-negation detector; only the control cells empty).
12. **`--limit` is dry-run-only**; when it is used the labels are restricted to the items actually
    sent, and the run is not a measurement.

**`[D-IMPL-243 #4, #5]` Merge rule RULED (b) + anchor-scoped `uncertain`:** `labels-final.jsonl` is produced
by `pack_merge --rule containment`: exact agreement, OR containment of one anchor by the other WHEN
`expected_polarity` AND `expected_value_raw_excludes_negation` agree (the SHORTER anchor is final — the more
permissive binding under `anchor_matches`, the less flattering to guess); polarity/flag disagreements and
partial overlaps stay EXCLUDED, never reconciled; an `uncertain` span excludes only the labels overlapping it.
The strict exact-agreement result (14 labels) is preserved at git `d0348886` and reproducible with
`--rule exact`. The change to the pre-registered rule was taken BEFORE any arm was scored; its authority is
D-IMPL-243. The shipped `labels-final.jsonl` therefore carries **34 labels over 22 items** (14 exact +
20 containment; 32 `negates` / 2 `affirms`; only the two control cells are empty). `polarity_probe.DIRECTIONAL_NOTE`
was updated to these numbers at the S68 close (two surviving `affirms` labels do not make the pack an
over-negation detector; the note says so).

### 3.4 Benefit floors (`bars.toml [tier1]`)

`gfail_fabricated_min_improvement` and `polarity_double_encoding_min_improvement` are the
minimum improvements over the incumbent for the arm to COUNT as a benefit. Improvement is
computed as `incumbent − candidate` on these lower-is-better rates. They are reported, not gated.

The gfail floor is named for the metric it is applied to — `fabricated_rate` (§3.1 item 1). It
was `gfail_not_in_canon_min_improvement`, which named a number no scorer emits: `not-in-canon`
covers BOTH a fabricated quote and a present-but-ambiguous one, and only the first is the
defect. `unlocated_failure_rate` (both partitions) remains reported and **may carry no bar**.

Both floors are subject to §0 item 5: a gfail or polarity `scored.json` that is partial or
under-loaded WITHHOLDS, in tier 1 exactly as in tier 2. Tier 1 cannot block a swap, but neither
may "the candidate earned it" be read off a probe that lost a third of its units.

---

**Pre-registered definitions (L4-fix fold, session 68).** `double_encoding_rate` = (`negates` claims
whose `value_raw` carries a negation token under the production predicate
`km.claims.scope_vote.has_neg_token`) ÷ (all `negates` claims the arm emitted for items this run
sent). It is LABEL-BLIND by pre-registration, because a label may legitimately expect the negation
to remain in `value_raw` (`expected_value_raw_excludes_negation: false`). The label-aware companion
is `value_raw_accuracy` (per labelled fact, over anchored labelled facts); `double_encoding_rate_anchored`
is the label-blind ratio restricted to anchored labelled facts. A label binds to a claim by verbatim
text (`common.anchor_matches`), never by claim index; when several claims anchor a label the scored
claim is `matched[0]` — the FIRST in emission order — so the scorer can never pick the arm's most
flattering match. Labelled items the run did not send (`--limit`) are excluded from every
denominator and named in `labelled_items_not_run`. Dispute exclusion is ANCHOR-scoped and is
performed by the merge lane: `labels-final.jsonl` holds the survivors, `labels-excluded.jsonl` is
read as the record of what was removed and why (`n_excluded_labels`, `excluded_by_reason`); the
scorer excludes nothing of its own.

## 4. Tier 2 — regression bounds and tolerance kinds

Each `[tier2]` bound carries its OWN `tolerance`. **A breach within the tolerance is a
CONDITION** (SWAP-WITH-CONDITIONS eligible); **beyond it, a NO-SWAP**. `abs-max` and `abs-min`
carry tolerance 0 ALWAYS — a hard floor or ceiling with a soft zone is simply a different floor
or ceiling, and `bars.load` refuses a file that gives one a tolerance.

| kind | passes when |
|---|---|
| `abs-delta` | the BENEFIT-SIGNED delta ≥ bound. The delta is `cand − inc` for a higher-is-better metric and `inc − cand` for a lower-is-better one, so one bars row never means two opposite things |
| `abs-min` | candidate ≥ bound |
| `abs-max` | candidate ≤ bound |
| `ratio-max` | candidate ≤ bound × incumbent |
| `ratio-min` | candidate ≥ bound × incumbent |

**Which metric each bound reads is PART OF THE PIN, not a scorecard constant.** Every `[tier2]`
row in `bars.toml` carries its own `file`, `metric` and `higher_is_better`, and the scorecard
cross-checks the file it opened against the one the row declares. Before the review fold the
bound named the number and `scorecard.py` decided — in a module constant the bars sha does not
cover — which JSON key it was compared on, so swapping `per_type_accuracy` for `accuracy` moved a
pre-registered bar without moving its sha.

**§4 as committed (L5-fix wording, session 68).** Every bound is read from the named FIELD of the
named file in `<run>/w1-ingestion/<arm>/tier2/`, candidate against the incumbent's same-day run.
A breach within its `tolerance` is a CONDITION; beyond it, a NO-SWAP. `abs-max`/`abs-min` carry
tolerance 0 always.

1. `stability_jaccard` (`abs-min`) is read from `stability.json.jaccard_shipped` — the SHIPPED
   span-bucketed assertion key (`_text_assertion_key`), because that is the key production's
   saturation vote counting uses. `jaccard_strict` and `jaccard_divergence` are REPORTED CONTEXT,
   never gated: a large positive divergence says two distinct facts pooled inside one 32-char
   bucket (OI-80); a large negative one says a bucket EDGE moved, not an answer.
2. `ocr_clean_median_cer` (`ratio-max`) is read from
   `ocr.json.by_language[<lang>].clean_tier_median_cer` (`quality_tier == "clean"`), per PACK
   language (`en`, `ru`) — never the manifest's per-page `detected_language`.
   `s61_clean_median_cer` is reported alongside and NOT gated (its membership depends on the
   arm's own runaway/near-blank pages). Neither may be compared with the session-61 headlines
   0.0173 (RU) / 0.0012 (EN).
3. `ocr_empty_output_pages` (`abs-max`, 0) is joined by `ocr_near_blank_pages` (`abs-max`,
   bound = the incumbent's count): OI-257 is the NEAR-BLANK class
   (`alnum_count < [ocr].near_blank_min_alnum`), of which empty output is the strict subset.
4. `realcorpus_floor` (`abs-delta`) is read from `realcorpus.json.deterministic_floor_recall`,
   scored against `silver-final.jsonl` (the frozen E5 leg-2 product; `silver-labels.jsonl` is the
   superseded intermediate; `excluded-disputed.jsonl` is outside both, D-IMPL-226). VALID only
   when both arms report `chunks_errored == 0`, the same `chunks_extracted`, and the SAME
   `unusable_chunks` (an arm-independent drop — §0 item 5, §3.1 item 5); otherwise the row is
   VOID, never a delta.
   ⚠ **This leg keys on the CURRENT corpus-A chunk ids** — `sample-chunks.jsonl` carries
   `km.chunks.chunk_id` values, `fetch_offsets` resolves them against the live `km`, and the
   silver facts join on them. The E-smoke full reset + re-ingest **re-mints every chunk id**, so
   after it this pack matches nothing: `build_batches` drops every chunk as "no km.chunks row",
   `unusable_chunks` becomes the whole sample, and the leg reports a recall over an empty
   denominator (`None`) rather than failing loudly. **R21 — E6 runs BEFORE E-smoke — is
   load-bearing for this leg, not a scheduling preference.** Running E6 after the reset would
   require re-deriving the sample and the silver join first: a new pack, and therefore a new pin.
5. `throughput_per_stream` (`ratio-min`) is read from `throughput.json.per_stream_tps_min` at
   `streams == width == 8 × served engines` (the per-ENGINE cap, D-IMPL-216 — never 2×).
   Additionally checked against the absolute floor `[tier2].min_decode_tps` in bars.toml, read in
   preference to `km.toml [extraction].min_decode_tps`, both recorded in `min_decode_tps_source`.
   Per-stream tps includes TTFT + admission wait: a conservative wall-clock reading.
6. `extraction_f1` / `resolution` / `contradiction` (`abs-delta`) are read from
   `tier2/<suite>.json.report`. A suite row is VOID — never a delta, never a pass — when
   `voided: true` (identity or placement moved between the before/after reads),
   `fence_present: false` (only `--allow-unfenced` dry runs may produce this; no dry run is
   evidential), `timed_out: true`, or `report_is_for_suite: false`.
7. `tier2/task.json.language_policy` is `{"status": "not_measured"}` in this build (km-eval's
   report carries no per-item answers; answer capture is deferred to the window-2 prep session,
   §8). The scorecard renders it NOT MEASURED and MUST NOT read it as a passing check;
   `[verdict].claim_plane_requires_task_leg` is unaffected — the leg's suite runs are what it
   requires. Reader definitions for the OCR/stability/realcorpus/throughput keys named above are
   what `[tier2]` rows' `file`/`metric` fields must name.

**Two additions to the above, folded from the Fable review of Task 10:**

- **`throughput_abs_floor`** is the `abs-min` bound that carries §4.5's absolute floor as a
  scorecard row rather than only as a leg-side `passing` flag: a candidate at 0.95× an already
  slow incumbent passes the RATIO and still misses the production floor that sizes the output cap
  and the 1,530 s decode deadline. Its value and the bare scalar `[tier2].min_decode_tps` are ONE
  number with two readers, and `bars.load` refuses a file where they disagree. Pin both from
  `km.toml:699 min_decode_tps = 46.5` (tok/s/stream) unless the review chooses otherwise.
- **`task_language_policy_violations`** is the `abs-max` 0 bound over
  `task.json.language_policy.mismatches` (§4.7). Its NON-MODEL mechanism (D-IMPL-191) is
  `tier2.language_policy_count`: a script-level comparison through `km.common.lang`
  (`dominant_script` vs `script_of_code`), no model in the loop. Its three states are distinct on
  the scorecard: `deferred-w2` when the leg has not run (which `claim_plane_requires_task_leg`
  already handles as SWAP-PENDING-W2), `unmeasured` when the leg RAN but its suites are not all
  ok or its policy count is `not_measured` — which WITHHOLDS — and a normal bound reading
  otherwise.

**The OCR bounds are applied PER LANGUAGE**, once for each language present in EITHER arm (the
UNION — a language one arm scored and the other did not is itself a finding, and an intersection
would silently drop it). A pooled CER would hide exactly the RU gap OI-191 exists about; a breach
in any language is a breach. **Each language row is its OWN condition** for
`[verdict].swap_with_conditions_max_breached_tier2`: a candidate breaching the CER ceiling in two
languages has two regressions, not one.

**Never `--write-gates`.** A validator arm must not be able to move `km.strata_gates` and change
what production treats as advisory.

**An unmeasured bound is never a passed one.** A bound whose file or metric is absent, whose leg
is VOID or PARTIAL (§0 item 5), whose two arms resolved DIFFERENT metric names, or which
`bars.toml` declares and the scorecard has no reader for, WITHHOLDS the verdict (invariant 5:
measured, not assumed). That last case is deliberately not a silent skip: a pre-registered bar
nobody applied is not a bar that passed.

**Exactly on the bound passes it.** Comparisons carry a 1e-12 epsilon, so a candidate landing on
its bar is `ok` rather than a breach produced by one subtraction's float noise.

**Rules the code enforces that this document had left unstated** (folded at the whole-change
review; each was already a refusal or a withholding in the build, and a rule enforced but never
written down is a rule nobody agreed to):

- **`streams_ok < streams` is partial** (§0 item 5). A `per_stream_tps_min` over the streams that
  survived is not a minimum.
- **`n_items_scored < n_items`, or a non-empty `excluded_items`, is partial** (§0 item 5). The
  stability leg excludes an item whose pass raised rather than scoring it as zero assertions —
  correctly — and that exclusion must then reach the scorecard.
- **`[meta].deliberately_inert` is a WRITTEN act.** `require_pinned` refuses a pinned file where
  any bar still holds its shipped inert value unless that key is named there; the name is the
  record that leaving it inert was chosen rather than forgotten.
- **A suite with `ok: false` is `unmeasured`, never a zero.** A `km-eval` run that exited
  non-zero produced no metric, and treating its absence as a bad score would be a number nobody
  measured.
- **A candidate arm record with `commit == "unknown"` is exit 4**, at registration and at the
  scorecard. The pin's anchor is a claim about a checkout; "unknown" is not a checkout, and
  skipping the git rules on it turned the one condition that defeats all of them at once into
  the condition under which none of them apply.
- **A `[tier2]` bound declared for the OTHER serving window is `unmeasured` in this reading**,
  with that as its stated reason — not "no reader is wired", and never a pass.
- **The window-2 task leg WRITES, and only where it is told to.** `km-eval run --suite task
  --adapter live` persists an `answers` row and its `retrieval_traces` for every gold question
  (`run_ask`). The leg REQUIRES an explicit `--task-dsn` whose database is not `km`, refuses
  (exit 4) otherwise, forces `KM_DATABASE_URL` for the subprocess, and records `db_written_to`
  in `task.json`. It is the only writing leg in the validator; everything else reads.

---

## 5. Tier 3 — integration mini-ingest flags

Tier 3 runs only for a candidate that passed 0–2, drains 15 documents through the whole pipeline
into the THROWAWAY database `km_e6`, and produces flags, not scores:

- **`failed_jobs`** — any failed/blocked job in the candidate's drain, against
  `[tier3].failed_jobs_max`.
- **`dispatch_alerts`** — any `DISPATCH_*` audit row. `DISPATCH_ENGINE_MISMATCH` means the
  dispatcher pinned to affinity mid-arm, which changes placement and therefore the measurement.
- **`advisory_rate`** moving by more than `[tier3].advisory_rate_delta_max` absolute. The advisory
  rate is the strata-gate machinery's visible output; a candidate that shifts it has changed what
  the system will TRUST.
- **document-set mismatch** — a sha present in one census and not the other; the per-document
  comparison is unsound and says so.

`[verdict].tier3_flag_blocks_swap = true`: **any tier-3 flag makes the verdict NO-SWAP.** A
missing `tier3/diff.json` WITHHOLDS.

**The `[tier3]` bars decide, never `census.diff`'s own constants.** `census.diff` flags
`failed_jobs` on any non-zero total and `advisory_rate` on its module constant
`ADVISORY_RATE_FLAG`; the bars declare `failed_jobs_max` and `advisory_rate_delta_max` for the
same two quantities. Both used to land in the same `flags` list, so whichever was stricter won —
and the census constant is not covered by the bars sha, which makes it exactly the
un-pre-registered bar D-IMPL-191 forbids. `diff.json` now emits `flag_records` as
`{kind, side, text}`; the scorecard DROPS the two kinds it has bars for and re-evaluates them
against the bars.

**An INCUMBENT-side failed job WITHHOLDS rather than condemning.** It says the BASELINE drain did
not complete, so every tier-3 delta is measured against an unsound comparator. A candidate must
not collect a NO-SWAP for its baseline's failure.

---

**Tier-3 document table (`[m7]` as amended, controller ruling at the L6 review fold, session 68 —
pre-registered).** Fifteen documents drawn from the E-smoke subset (`python
eval/tools/e_smoke_subset.py --out /tmp/s.json`, 30 rows, file order = sha256 order) by this rule:
**one document per `source_type` first, in the smoke subset's file order; then fill to 15 by the
remaining `(source_type, language)` cells, in the same file order.** This supersedes the original
cell-ordered rule, which produced a table with no `other`, `spreadsheet` or `code` document, so a
candidate regressing on any of those source types could not be observed by tier 3 in either
direction. The table is pinned by sha256 in `scripts/e6/docs.tsv` (header records the rule and the
manifest sha `c569a9406ce5f1057cbbf38e0901fd9467588db2a5de1b3656471a854b8c1e59`, 669 rows): 11
source types (all present in the subset), 5 language values, 15 distinct cells; `mhtml` format
coverage is the accepted cost. Both arms run the same table; the arm's `docs-table.txt` records its
path, sha256 and row count. **Dispatcher alerts** are derived from two `GET /status` snapshots
(SUBMITTED, DRAINED — `tier3/dispatch-status-{start,end}.json`; `source: "status-snapshots"`), never
from `km_e6`'s audit log (the production dispatcher writes alerts to production `km`): a mismatch is a
latch (`placement != free`), drift is a weights change across snapshots; a missing snapshot reads
`source: "unavailable"` and its 0 is "not measured". Guards P1/P2/P3/P4/P5/P8–P12 are asserted by
the scripts; P6 is operator discipline; P7 is inverted on purpose (every E6 arm is a dispatcher-ON
arm, D-IMPL-217).

## 6. Verdict rules (prose statement of `bars.toml [verdict]`)

Applied in exactly this order:

1. **Any WITHHELD reason ⇒ `VERDICT WITHHELD`**, with the reasons printed in place of the
   verdict. Withheld reasons are: bars not pinned (including an INCOMPLETE pin — a blank
   `[meta]` field, a bar still at its shipped inert value and not declared, or a non-positive
   `emission_recall_floor_high`); a missing arm record; the candidate and baseline being the
   same directory; a missing or NON-EVIDENTIAL scope probe (§0 item 5, and a null
   `control_leakage` — "we could not tell" is not a NONE rating); an unmeasured tier-2 bound,
   which now includes a VOID or PARTIAL leg, a metric-name mismatch across arms, a bound whose
   declared file the reader disagrees with, a bound with no reader at all, and a window-2 task
   leg that RAN but whose suites are not all ok or whose `language_policy` is `not_measured`; a
   missing `tier3/diff.json`; an INCUMBENT-side tier-3 failed job; a missing `tier0.json`; a
   DISQUALIFIED tier 0.
2. **Any tier-3 flag ⇒ `NO-SWAP`** (`tier3_flag_blocks_swap`).
3. **Scope rating ≠ `swap_requires_scope_rating` (HIGH) ⇒ `NO-SWAP`.** MODERATE never swaps.
4. **Any tier-2 bound breached BEYOND its tolerance ⇒ `NO-SWAP`**, regardless of benefits.
5. **More than `swap_with_conditions_max_breached_tier2` bounds breached within tolerance ⇒
   `NO-SWAP`.** The count is over ROWS, and the per-language OCR rows are separate rows: a CER
   breach in `en` and `ru` is two conditions against a bar of one.
6. **Exactly that many or fewer, and at least one ⇒ `SWAP-WITH-CONDITIONS`**, each condition
   named.
7. **Otherwise ⇒ `SWAP`.**
8. **`claim_plane_requires_task_leg`**: when the window-2 task leg **has not run**, a `SWAP` or
   `SWAP-WITH-CONDITIONS` becomes **`SWAP-PENDING-W2`**. A `NO-SWAP` is unaffected — a NO-SWAP
   does not need window 2 to be a decision.
   The parenthetical "(or is stamped `voided`)" is REMOVED: nothing ever wrote a top-level
   `voided` on `task.json`. `run_task_leg` stamps `voided` on each SUITE body inside `suites`,
   so the rule described a key that does not exist and read as coverage that was not there. A
   voided task suite is handled INSIDE the task block: the scorecard applies the void rule to
   each suite body in `suites`, a void suite is named in `suite_reasons` and drives the block's
   `ok` to not-True, which leaves the `task_language_policy_violations` row `unmeasured` — and
   an unmeasured bound WITHHOLDS, which is stricter than SWAP-PENDING-W2.

Refusals are NOT verdicts. A moved bar, a moved overlay, a wrong `baseline_run` or a stamp
violation exits **4** and renders nothing: the evidence is inadmissible, and there is nothing to
weigh.

---

## 7. The baseline row

The incumbent's scorecard is **re-run once per SERVING WINDOW** (design §2.7, Fable F10), not per
comparison: candidates probed serially in one window share that baseline, which is the same
evidential value at a fraction of the cost.

⚠ The incumbent and a candidate **cannot be served simultaneously** (one machine, ingestion XOR
retrieval), so a same-window baseline means an owner stack swap inside the window; the run
contract schedules it.

Every incumbent number must be scored BEFORE `[meta].pinned_utc` — that is the real freeze on the
baseline, and the scorecard enforces it file by file. **The one exemption** is the incumbent's
`scope/scored.json`, re-scored after the pin under the pinned overlay; it is accepted only when
its `raw_sha256` equals **`[meta].baseline_scope_raw_sha256`, recorded AT THE PIN**, the
`raw.jsonl` on disk still hashes to that same value, that log's header row's `started_utc`
pre-dates `pinned_utc`, and its `overlay_sha256` equals `[meta].overlay_sha256`. The arithmetic
may post-date the pin; **the model time may not.**

The pin-recorded sha is what makes that enforceable. Comparing the scored file only against
whatever `raw.jsonl` sits in the directory today is circular: a `scope --resume` after the pin
appends fresh model time to the log, re-scores from it, and the exemption still passes because
both sides moved together. That is why "no `--resume` after the pin" is a standing rule (§1.3)
AND a mechanism.

**Never compare against a historical number where a same-day one is available** (design F4).
Historical figures that appear on a scorecard (session-9's gfail floor, session-60's 49.8 %,
session-61's RU CER) are printed as CONTEXT with the reason they are not comparable.

Baseline row for window 1 (to be filled at the pin, from the run, not from memory):

| field | value |
|---|---|
| run root | *(filled at the pin)* |
| `baseline_run` | *(filled at the pin)* |
| served weights (dispatcher `engine_identity`) | *(filled at the pin)* |
| placement | must be `free` |
| owner attestation | *(filled at the pin)* |
| `pinned_utc` / `pinned_commit` (the pin commit's PARENT) | *(filled at the pin)* |
| `pin_tag` (annotated) | `e6-pin-w1-ingestion` |
| `baseline_scope_raw_sha256` | *(filled at the pin)* |
| `deliberately_inert` | *(filled at the pin — empty is the expected answer)* |

---

## 8. Window 2 (placeholder)

**Filled in the window-2 preparation session.** The machinery (Task 12) is deliberately not
built, so nothing here is a bar yet. Two decisions are already owed and are recorded so they are
not re-derived:

- **`[G-carry]`** A window-2 `incumbent` (reranker / embedder baseline) registers AFTER
  `pinned_utc`, so the incumbent stamp rule must be **window-scoped**, or window 2 gets its own
  `[meta]` pin block. That decision must ALSO window-scope `register_arm`'s exit-5 and the
  scorecard's bars-sha check, or give window 2 its own bars file — a second `[meta]` block in the
  SAME `bars.toml` would make every window-2 candidate exit 5 against the window-1 freeze.
- **`[m5]`** Attribution conditions for a unified-embedder delta: identical reranker (family probe
  + attestation); identical HNSW build state (REINDEX both arms or neither); identical
  `retrieval.hnsw_ef_search` and the copied `km.config` overlay; `dimensions=1024` passed
  explicitly and recorded; FTS + RRF dilute the embedder delta and the scorecard must say so; the
  rerank input guard tokenizes with the BGE tokenizer regardless of the candidate reranker.

The **interval arm (OI-249)** is an off-production capability arm and is explicitly **outside the
benefit tally** (design §2.3); it is built in the window-2 prep session and printed in its own box.

---

## 9. The claim-plane consequence

**An extraction candidate is a CLAIM-PLANE candidate.** In ingestion phase the resolve
disambiguator, the contradiction rationale and entity/topic page synthesis all resolve to
`[extraction].endpoint` (`config.generate_model`, config.py:470-483), and `km-generate` in
retrieval phase is documented as the SAME weights. Swapping extraction therefore swaps the claim
plane (design §2.4 Fable F7, §2.6).

**Owner ask 1 (`[B2]`), to be answered at the pre-execution review — one decision, two options:**

- **(a)** `km-generate` follows the chosen extraction model — one weights identity, the design's
  assumption.
- **(b)** They diverge — and then the retrieval-phase claim plane is a SEPARATE candidate row with
  its own task-suite leg.

**Under either option** the task-suite + language-policy leg for the CHOSEN extraction candidate
runs in **window 2** (Task 7 leg `task`), scheduled in the run contract — and under **option (b)
that leg is served with the CHOSEN EXTRACTION CANDIDATE's weights behind the `km-generate`
alias**, not with whatever the owner's divergent retrieval choice is. The leg exists to answer
"does swapping extraction break the claim plane"; running it against different weights answers a
different question and would let the pending swap be discharged by a measurement of something
else. Option (b) therefore costs TWO window-2 task legs — one on the extraction candidate's
weights (which is what clears `SWAP-PENDING-W2`) and one on the divergent `km-generate` weights
(which is the separate candidate row's own evidence) — and the run contract schedules both. Until it exists,
`bars.toml`'s `[verdict].claim_plane_requires_task_leg = true` makes the scorecard render
**`SWAP-PENDING-W2`, never `SWAP`** — the non-model mechanism that keeps "we still have to check
the claim plane" from being a sentence someone remembers.

**The certificate clause (design §2.6, risk 4).** The adjudication certificate's `scoring_sha` is
BLIND to model identity (`campaign.py:60-70`, verified). Two gaps must close before an `--apply`
refusal is implementable:

- **(a) the recording act** — NOTHING recorded the served model at the 2026-08-23 certification,
  so the incumbent's root-weights fingerprint is written into the adjudication cert record
  retroactively (owner-attested) or, cleaner, at the E-final relight when the certificate is
  re-earned anyway;
- **(b) the read path** — the gateway alias cannot answer "what weights serve `km-generate`". For
  ingestion-phase claim-plane work the dispatcher's `engine_identity` (D-IMPL-217 / OI-244) is the
  reader; for `km-generate` in retrieval phase the read is an owner serving-manifest attestation,
  named in the run record.

With both in place: **the NON-MODEL mechanism (D-IMPL-191 companion rule) — `--apply` refuses when
the live claim-plane identity differs from the certified one.** It is a **validator-mandated
deliverable of the FIRST SWAP**, not optional, and it is deliberately NOT built by the E6 build
plan. This section is the trigger record.

---

**Written 2026-09-04, before any arm was served.** The rules above are mirrored as data in
`bars.toml` (`[scope]`, `[tier1]`, `[tier2]`, `[tier3]`, `[verdict]`) and enforced by
`eval/tools/model_validator/{bars,scorecard}.py`, so the runner cannot print a verdict the reader
did not agree to in advance.

**`[D-IMPL-243 #1]` RULED → option (a), one weights identity:** the winning extraction model is what the owner
serves as `km-generate` in retrieval phase; the window-2 task-suite + language-policy leg runs on the chosen
candidate served as `km-generate`; the adjudication certificate is re-earned once at the E-final relight
(design §2.6); `config.generate_model`'s "same weights" assumption stays true.

---

## POST-PIN RECORD (2026-09-05, session 69) — NOT an amendment; the pin `e6-pin-w1-ingestion` is untouched

Window 1 ran to completion (D-IMPL-245): verdict NO-SWAP by rule 3 (scope rating NONE). Under §1.3's standing rule "a bar
that turns out to be wrong is recorded as wrong against the reading it produced, and its defect is filed", two bars are so
recorded: **`[scope].emission_recall_floor_high = 0.20`** — the metric measures agreement with a closed key vocabulary
neither model was shown (the deployed prompt names no scope keys; both models put the discriminator in `entity_surface`),
its ceiling under the arms' actual emissions is ≈ 0.07–0.11, so the floor was unreachable by construction (OI-287;
`eval/reports/session-69/e6/investigations/scope-recall-fable.md`); and the **OCR all-pages headline / runaway counts** on
the RU pack, which is 45 % forced incumbent-failure pages by its session-61 design (OI-288;
`…/investigations/ocr-runaway-fable.md`) — the gated OCR bars (clean-tier CER, empty, near-blank) were sound. Round 1b is a
NEW pre-registration (`w1b-ingestion`, `docs/plans/evolution-2/e6-round-1b-plan.md`) with its own bars and tag. Lesson for
every future pin (to become §1.3 step 4b): for each bar, state what property of the MODEL moves the number, what else moves
it, and its ceiling/floor under the arms' real emissions; refuse a threshold above a ceiling.
