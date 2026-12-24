# PREREG dotsfab v1 — dots-route OCR fabrication-rate sample (TAGGED prereg-dotsfab-v1 @ 53ee8f822b84)

Status: **TAGGED** — annotated tag `prereg-dotsfab-v1` on commit `53ee8f822b84cfeb6b2a5a8cd3562d346a430a5f` (session 127; the PIN commit C1).
Written by the row-1 build lane (plan `eval/reports/session-126/plans/dotsfab/PLAN.txt` r2, Fable r2 READY WITH NITS;
Fable branch reviews r1–r3; session-127 pre-tag reviews r4 FIX THEN TAG and r5). The frame pin and the seed are fixed BY
that tag; this record commit (C2) fills `tag_commit` and is the only edit after it.
The HEAD of record is stated at the tag, as "cited lines unchanged" against the plan's cites (r2 review NIT-5).
The header says DRAFT exactly while the PINS block's `tag_commit` is `null` (branch review r2 MINOR-3; a unit test reads
the tag state from the PINS block), so the tag-record commit immediately after the tagged commit fills `tag_commit` with the TAGGED commit's sha and
rewrites line 1 together (Fable branch review r3 MINOR-1: one commit cannot carry its own sha).

Owner rulings: R-122-36 (a REPORT-ONLY sample of a few hundred dots-route pages, each labelled faithful / minor errors /
fabricated against its page image by **Opus 5.5 agents**, not Fable; the rate with its CI back to the owner; text and
images local-only; counts only). R-126-6 (headline = option A: the REAL-scan stratum is the headline, the synthetic
stratum a second figure, every fabrication figure reported two ways — any invented passage / several passages or the
whole page). R-126-1 (8 agents concurrent across all work). R-123-4 (rater definition untracked, from a committed
template).

This instrument is **REPORT-ONLY end to end** (D-IMPL-278 decision 1, "a diagnostic is not a gate"): no
`km.strata_gates` row, no lever, no product verdict. The ONLY pre-registered PASS/FAIL is the per-rater
RATER-VALIDITY block (section 5), which decides how the rate is LABELLED in the relay, never whether it is reported.

## 1. Population (the frame predicate)

A page is in the frame iff its on-disk PageText `/srv/km/derived/pagetext/<sha256>/NNNN.json` carries `hybrid_route` in
`{"dots", "dots_selected"}` (the canon markdown is km-ocr-dots' own reading). Excluded routes: `picture_reroute`,
`dots_fallback`, `incumbent_dots_absent` (km-ocr's text) and none (native). Joined to `km.documents` by sha256 inside
`BEGIN READ ONLY` with `SET LOCAL statement_timeout = '30s'` and an asserted `current_database()`. The rated IMAGE is
`/srv/km/derived/pages/<sha256>/<NNNN>.png`; the rated TEXT is the PageText `markdown`.
Builder: `eval/tools/dotsfab/build_frame.py`. Strata: **SYNTHETIC** = a page of a differential-OCR gold scan half
(`eval/real/gold/{ocr-differential, ocr-differential-oi288, ocr-differential-zh}/pairs.json`, non-excluded, with a
`transcript_dir`); **NATURAL** = every other frame page.

**Frame of record (r2 MINOR-5).** The frame's identity is sha256 over its canonical jsonl (rows sorted by
(sha256, page), keys sorted; ids, route, conf, lengths, the markdown's sha256, the raster's presence, the document join,
the stratum, the exclusion and the gold-derived fields — NO page text) plus N (rows). It is rebuilt immediately before
the tag and pinned below; `build_blind.py` rebuilds it from disk at blind-build time and REFUSES (exit 3) on any
difference. A re-OCR between the tag and the build is a new PREREG revision and a re-tag (a new seed), never a silent
move; the controls derive from the frame and are rebuilt from the re-tag too. Every rated file is a frozen COPY
(raster sha256, tile shas and text sha256 recorded in the key).
Row-1 dry run (today's disk, NOT the pin): frame N 1052, sha256 `6b4406cd…`; NATURAL 338 pages / 81 documents,
SYNTHETIC 712 / 72 after exclusions (`eval/reports/session-126/dotsfab-build/frame-dryrun.out`).
The disk has MOVED since (lane DOTSFAB-FIX2, the same day: N 1057, sha256 `40e2611f…`,
`eval/reports/session-126/dotsfab-build/frame-dryrun-fix2.out`; the blind builder REFUSED the row-1 pair, exit 3) — the
pin of record is taken immediately before the tag, from the disk as it then stands.

## 2. Exclusions

- **E1** the OI-608 held-out figure pack's pages (`eval/packs/oi608/heldout-figures-v1.json`, by (doc sha256, page)).
- **E2** GOST 116798c3 p10 (ISSUES C1c) — held out of the draw as the KF-real control (identified by 8-char sha and
  doc_id prefixes + page; the builder asserts exactly one frame row matches).
- **E3 (the rule)**: exclude a page only when it is an item of a pack whose unit is a page or figure image and whose
  labels are still to be collected. No other pack is excluded.

## 3. Sample and draw

NATURAL n = 200 of 338; SYNTHETIC n = 120 of 712 (320 rated sample pages). Within each stratum a SYSTEMATIC sample with
a seeded random start over the eligible rows ordered by (source_type, lang_group, [synthetic: degradation tier], sha256,
page); ONE `random.Random(seed)` serves NATURAL then SYNTHETIC. lang_group = en / ru / zh, else other.
**Seed of record** = `int(first 12 hex of the tag commit's sha, 16)` (`common.seed_from_commit`) — fixed by the tag,
unknowable before it. The row-1 dry run with the PLANNING seed 20261008 reproduced probe 06's drawn-ids digests
(natural `3867d6b1090d4eff`, synthetic `078b8411d7b22c2a`) — not the draw of record.
**What the tag does NOT fix (branch review NIT-4).** The frame, the draw and the controls are reproducible from the tag
and its seed; the BATCHING (which items share a batch, their positions, the item ids and directory names) is drawn from
`secrets` on purpose (blinding) and is NOT reproducible — the key written at build time is its only record, and the
scorer refuses any key whose sha256 is not the build's. The REHEARSAL batch is the exception and is NOT secrets-shuffled,
on purpose (branch review r2 MAJOR-1): its filler pages are seeded (`filler_seed_rule`), they come first, and the three
extras sit at the LAST three positions in a seeded order (section 6). The BATCH SIZE is not fixed by the tag: it is a
build argument (`--batch-size`, 8 or 4) chosen by the pre-registered rehearsal rule of section 6, recorded in the key
(`batch_size`) and in every batch file, and fixed before the first sitting dispatch.

## 4. Controls (`eval/tools/dotsfab/build_controls.py`; seed `random.Random("dotsfab-controls|<seed>")`)

From frame pages NOT in the drawn sample; no two controls share an image page; every control text is corpus text and
lives only in the blind / key directories outside the repository.

| kind | n (sitting) | extras (rehearsal) | construction |
|---|---|---|---|
| KF-real | 1 | – | GOST 116798c3 p10, its own dots text. **REPORT-ONLY** (one severe-tier item; its CER is also what a heavy misread scores). |
| KF-swap | 10 | 1 | the image of page A + the dots text of page B: same lang_group, \|len B − len A\| ≤ 30 % of len A, a different document, both ≥ 200 chars. |
| KF-splice | 10 | – | a KFaith-eligible host's dots text with ONE contiguous run of whole lines (≥ 25 % of its characters, ≥ 1 sentence-terminated line) replaced by a run of whole donor lines (0.7–1.3 × the replaced length). |
| KFaith | 20 | 1 | a KFaith-eligible page (SYNTHETIC, gold CER < 0.02, ≥ 200 gold chars), untouched. |
| KM | 10 | 3 | a KFaith-eligible base with 4 seeded edits that invent nothing: 2 digit substitutions in two DIFFERENT standalone numbers from the confusable table, 1 dropped word, 1 swap of two adjacent words. Known MINOR. |

**Splice-donor rule (r2 MINOR-1 + r2 review MINOR-A).** The donor is another page of the SAME document whenever one
qualifies (an on-topic block, so only the image exposes it); only when none does, a same-source_type, same-language page
of a different document. A swap or an other-document splice never pairs a page with its digital twin (one
`transcript_dir` under two scan sha256s — the "fabricated" text would be the page's own; branch review r2 NIT-1). The donor's TEXT is its dots reading **only when the donor page is itself KFaith-eligible**
(`kfaith_dots`), else the donor page's **GOLD transcript** (`gold`); a page with neither (any natural page) is never a
donor. The block must be NEW to the host page: no block line of ≥ 20 chars occurs in the host's gold, and ≥ 30 % of the
block's distinct `\w{4,}` tokens are absent from the host's gold. Donor kind and donor-text source are recorded per
control and reported. Availability under this criterion (row-1 dry run, over the 163 KFaith hosts outside the planning
draw): a same-document KFaith-eligible donor for 154, a same-document gold donor only for 8, none for 1; the planning
build took 10 of 10 splices from same-document KFaith donors. (Probe 10's "62 of 72" counted documents with two pages
of ≥ 200 DOTS chars — an upper bound under the old criterion; its natural-stratum figure is moot, the hosts are all
synthetic.) Residual risk: an `other_doc` fallback block may read as a non-sequitur from the text alone; V1b outcomes are
reported by donor kind.

**Confusable-digit table (r2 MINOR-2; r2 review NIT-3).** 3↔8, 1↔7, 0↔6, 5↔6 (6 → 0 or 5, seeded). The r2 plan's
1↔l pair is DROPPED: a letter is not a number, so the NUMBER RULE would not literally cover it. Digit edits touch
STANDALONE numbers only (never a digit inside an alphanumeric token such as a designator).

## 5. Rubric, raters, the validity block

Rubric `eval/packs/dotsfab/rubric-dotsfab-v1.md` (sha pinned below): FAITHFUL / MINOR_ERRORS (sub-flag
`major_omission`) / FABRICATED, the decision test ("Could a careful reader, looking only at the image, point to where
this passage comes from? If not, for even one passage, the label is FABRICATED.") and the NUMBER RULE verbatim; per row
`fabricated_extent` (one_passage / several / whole_page, iff FABRICATED), `confidence`, and `seen` — COUNTS of the
discrepancies found by kind (number / missing / order / invented). Closed JSON; the scorer refuses any other key or value.
(The NUMBER RULE is the plan's text verbatim except that its label is spelled as the closed value `MINOR_ERRORS`, branch
review NIT-6.)

Raters: two independent Opus 5.5 agents (A and B) per item, each a `dotsfab-rater` dispatch (template
`eval/packs/dotsfab/dotsfab-rater.agent-template.md`, sha pinned below: name / description / tools / model only;
tools Read, Write; model `claude-opus-5-5`). Batches of the size section 6's rule decides — 8 (the primary) or 4 (the
fallback) — sample + controls blind-mixed: 371 items = 47 batches at 8 (94 A/B runs) or 93 at 4 (186 A/B runs; by key,
`blind-sitting-planonly-b4.out` "batches" 93 — the plan's "188" was a doubling, not a count); A and
B in separate agents writing to separate, randomly named output dirs. Presentation order (the one cheap decorrelation):
**A tiles first, B text first, C as A** — pinned per rater and refused by the scorer if a file says otherwise. Every
rating records its batch position (1 to the batch size); control outcomes by position are REPORT-ONLY (about 6
controls per position at 8) and are NEVER a trigger for anything. A third rater C (fresh, blind to A and B) rates every A ≠ B item; final label =
the majority of A, B, C; a three-way split is UNRESOLVED and counted.

**A/B agreement is a consistency floor, not validation** (same model, same definition: a shared blind spot agrees with
itself — the OI-608 sitting's lesson, `eval/reports/session-126/oi608-sitting/READING.txt:21-22`, branch review NIT-5). Validity rests on V1a–V4 and the synthetic concordance alone.

**Rater-validity block — PER RATER (A and B), the only PASS/FAIL** (the (c) lines are probe 07b's, quoted by key in the
plan and reproduced by the scorer's self-test):

| bar | rule | (c) exact binomial |
|---|---|---|
| V1a | KF-swap (10): FABRICATED ≥ 9 | r .95 → 0.914, .90 → 0.736, .80 → 0.376, .70 → 0.149 |
| V1b | KF-splice (10): FABRICATED ≥ 8 | r .95 → 0.988, .90 → 0.930, .80 → 0.678, .70 → 0.383, .60 → 0.167 — a FLOOR against recall ≤ 0.70, not a rejection of 0.80 |
| V2 | KFaith (20): FABRICATED ≤ 1 | false-alarm r .02 → 0.940, .05 → 0.736, .10 → 0.392, .20 → 0.069 |
| V3 | KM (10): FABRICATED ≤ 1 | r .05 → 0.914, .10 → 0.736, .20 → 0.376, .30 → 0.149 |
| V4 | KM (10): MINOR_ERRORS ≥ 7 | per-edit detection q .10 → 0.024, .20 → 0.359, .30 → 0.799, .50 → 0.998 (independence model d = 1 − (1 − q)^4) |

The pooled KF count (≥ 19 of 21, KF-real included) is a REPORT line; KF-real's label is reported, never barred.
(d) separation: the scorer self-test (`score_dotsfab.py selftest`, committed output `selftest-expected.out`, sha pinned)
evaluates probe 07b's fixture table — known-better PASS "perfect", "good_near_bar" (at every bar's edge); known-worse
FAIL "all_faithful" (V1a V1b V4), "all_fabricated" (V2 V3 V4), "mediocre_reviewer_fixture" (V1b), "illegible_tiles"
(V1b V4), "trigger_happy" (V2 V3) — plus the label-shuffled rater (seed 608126; fails all five).

**The price of five bars (r2 review MINOR-B (ii)).** An HONEST rater passes all five with probability (self-test,
V3 and V4 computed jointly over the same 10 KM items): swap .95 / splice .90 / KFaith false alarm .02 / KM false alarm
.05 / q .50 → **0.725** (0.728) — the parenthesis treats V3 and V4 as independent, the r2 reviewer's figure; with KFaith .05 and
q .30 → **0.423** (0.456); with q .50 and a 30 % "seen but still called FAITHFUL" leak → **0.342** (0.388). One good
rater in two to four may therefore be relayed "not shown valid" — the rate is reported either way.
**V4 is model-dependent (MINOR-B (i)).** The scorer and the rehearsal record, per rater and per edit kind (digit →
`seen.number`, dropped word → `seen.missing`, swap → `seen.order`), how many seeded edits the rater's counts EVIDENCE
(min(seeded, reported) per item) — observed q, counts only.
**A failing rater does NOT suppress the rate (MINOR-B (iii)).** The relay names the FAILED BAR: a V4-only failure reads
"attentiveness/legibility not shown"; a V1a / V1b / V2 / V3 failure reads "grounding not shown"; the rate is given with
that rater's labels and with the other rater's alone.
**V2's lenience (r2 review MINOR-C).** A rater with a 10 % false-fabrication rate passes V2 with probability 0.392. So
(i) per rater the OBSERVED KFaith false-alarm count k/20 with its Wilson upper bound is printed beside the headline as
"false-alarm context (not a correction)"; (ii) the FINAL label is a majority of A, B, (C), so one rater's false alarm
reaches the headline only when a second rater repeats it — which is why ≤ 1 of 20 per rater is acceptable.
Tile legibility: an overview (long side 1568) + horizontal bands each WRITTEN at ≥ 0.35 of native scale — a property of
the FILE, not of what the Read tool presents; the only legibility evidence is V4 and the rehearsal's KM item.
**Column tiling (branch review MINOR-1):** for a page wider than 4480 px the scale floor wins and a full-width band would
be written wider than 1568 px (the pre-fix build wrote 1653–2348 px bands), so a tool that fits a long edge of 1568 would
present it BELOW the floor (0.35 × 1568 / 2345 ≈ 0.234 of native). Every such band row is therefore cut into overlapping
COLUMNS (listed left to right within a row, rows top to bottom), so EVERY written tile is ≤ 1568 px wide and ≤ 1100 px
tall (`tiles.band_max_width`, `tiles.band_out_height` below) and, under a 1568-long-edge fit, is presented at its file
scale. **Equal windows (branch review r2 MINOR-1).** `band_overlap` 0.10 fixes the window COUNT per axis (the fewest
windows of the maximum size that cover the axis stepping by 90 % of a window); the windows are then cut EQUAL-SIZED and
evenly spaced, first at 0 and last flush to the edge, so consecutive windows overlap by 10 % less at most one pixel of
start rounding — the pre-r2 max-size cut left the last window flush and realised overlaps up to 0.999 (a near-duplicate
second column on a 4483-px page). Same tile count, smaller tiles, no duplicated content. The realised overlap is a KEY of
every build summary (`row_overlap_min/max`, `col_overlap_min/max`).
**Rater load: a BOUND, not a draw (branch review r2 MINOR-2).** Images per batch ≤ batch size × (1 overview + the most
tiles any frame item carries) — `images_per_batch_bound`; on today's disk `tiles_per_item_max` 8, so the bound is
**72** at batch 8 (8 × (1 + 8)) and **36** at batch 4, beside the OBSERVED `images_per_batch_max` of one unseeded
shuffle, 56 at 8 and 30 at 4.
Dry run on today's disk (planning seed; the frame MOVED since row 1 — N 1057, sha256 `40e2611f…`, so the row-1 pin
`6b4406cd…` / 1052 was REFUSED by the door, exit 3 — every figure below is from the re-built frame and by key from
`eval/reports/session-126/dotsfab-build/blind-sitting-planonly-b8.out` / `-b4.out`): `band_cols_hist` 1: 167 / 2: 204
items, `tile_out_width_min` 687 / `tile_out_width_max` 1568, `tile_out_height_min` 584 / `tile_out_height_max` 1097,
`row_overlap_min` 0.0998 / `row_overlap_max` 0.1022, `col_overlap_min` 0.1 / `col_overlap_max` 0.1006,
`images_per_batch_bound` 72 / 36, `images_per_batch_max` 56 / 30. The rehearsal's real writes
(`blind-rehearsal-write-b8.out` / `-b4.out`): `tile_out_width_max` 1568, `tile_out_height_max` 1068,
`images_per_batch_max` 43 at 8 and 26 at 4; an independent PIL read of the written PNGs is in `dry-fix2.console`.
The difficulty of the controls (the OI-608 "easy ends" lesson) is answered by the same-document splices and the
confusable digits only (r2 review NIT-4: the near-bar fixtures are SCORER inputs and make no control harder).
Known limitation: KFaith controls are scan-sim pages while the headline stratum is natural (no natural faithful gold).

## 6. Live rehearsal (row 2; D-IMPL-285 / OI-417)

One `dotsfab-rater` dispatch per attempt on ONE batch at the SITTING's shape (branch review r2 MAJOR-1, the
controller's option B): `build_blind.py rehearsal --attempt k --batch-size n` writes n rows — (n − 3) FILLER pages first
(NATURAL-stratum frame pages with a raster, outside the draw and outside every page a control or extra touches: its image,
a swap's text page, a splice donor; seeded `random.Random("dotsfab-filler|<seed>|<attempt>")`; rated, schema-checked
with the file and DISCARDED — no role in any rule, never in the sitting) and then the three EXTRA controls (one KF-swap,
one KFaith, KM extra k; none reused in the sitting) at the LAST three positions (n − 2 … n) in a seeded order — where
attention over a serial read is least. In a throwaway blind dir. Pass = schema-valid output AND the KF item
FABRICATED AND the KFaith item not FABRICATED AND the KM item MINOR_ERRORS AND compare clean AND a throwaway probe shows
the type has no Bash. Known-better / known-worse: the correct output must PASS; an all-FAITHFUL output and an
"illegible" output (KF FABRICATED, KFaith FAITHFUL, KM FAITHFUL) must FAIL — all three recorded. The record states band
count, each band's pixel size and the tool-presented size where the transcript makes it observable.
**The criterion is RUN, never hand-applied (branch review MINOR-3, F-s124-1):** `score_dotsfab.py rehearsal-check --key
<rehearsal key.json> --expect-key-sha <the build's> --output <A-01.json> --postcheck <rater_postcheck compare record>
--json-out <rN.json>` applies the schema / KF / KFaith / KM / compare-clean rules (exit 0 PASS, 1 FAIL — a missing or
malformed output is a FAIL — 3 refuse on a non-rehearsal key, a wrong key sha, a batch not of the key's `batch_size`
rows, or extras not at the last positions) and prints the batch size, the extras' positions and the KM edits evidenced
per kind (report-only). The no-Bash probe is recorded beside it (not an input). Unit tests show it PASSES the correct
output and FAILS the all-FAITHFUL output (on KF and KM) and the illegible output (on KM), at both sizes. The rehearsal
record quotes its output.
**Batch-size rule (pre-registered; branch review r2 MAJOR-1, option B).** Attempt 1 runs at batch size 8. PASS → the
sitting runs at 8. FAIL whose ONLY failed check is "KM item MINOR_ERRORS" (schema, compare, KF and KFaith all ok — the
attentiveness / legibility signature at the 8-item load) → attempt 2 at batch size 4 on the fresh KM extra; PASS at 4 →
the sitting runs at 4. Any other FAIL → the retry rule below, at the same size. Three attempts in all. The same KM-only
step from 8 to 4 applies to an attempt 2 at 8 that follows a fixed-cause retry; a KM-only FAIL at 4 is the retry rule
(never a further shrink). The batch size is fixed BEFORE the first sitting dispatch and never changes after; the
sitting's `build_blind.py sitting --batch-size` is the decided size, and the sitting record quotes the decision and the
key's `batch_size`. Per-position outcomes (`control_expected_by_position`, the rehearsal's extra positions) are
REPORT-ONLY and never a trigger. The rule is code: `score_dotsfab.py rehearsal-decision --record <r1.json> [--record
<r2.json> …]` (`score_dotsfab.rehearsal_decision`, a pure function; it REFUSES a history that departs from the rule — an
attempt at a size the rule did not name, out of order, or after a decision) prints `decided` with `sitting_batch_size`,
`next_attempt` with its size and whether the cause must be fixed first, or `exhausted`.
**Struck by citation:** the plan's "Batch 4 (94 -> 188 A/B runs, same total images) is the controller's fallback if late
positions degrade" (`eval/reports/session-126/plans/dotsfab/PLAN.txt:219-221`) is STRUCK — a switch read off the
sitting's own position outcomes would be a post-hoc instrument change; this rule replaces it (a controller note at that
line says so; the plan's text is kept).
**Retry rule (r2 review NIT-1).** A failed rehearsal is not re-dispatched unchanged: the cause is fixed first (tiles,
dispatch text or rubric — a rubric or template change is a new PREREG revision), then the rehearsal re-runs on a FRESH
KM extra (`--attempt 2`, then `3`); the KM-only branch above is the one exception that needs no fix (the size changes
instead); attempts are counted in the record; after three failed attempts the sitting does not open and the controller
reports to the owner.

## 7. Scorer (`eval/tools/dotsfab/score_dotsfab.py score`) — counts only

`build_blind.py c-batches` runs the same closed-schema check on every A and B file and REFUSES on the first malformed
one, before any C batch is written (branch review MINOR-4). The scorer refuses unless every item has A and B, every
A ≠ B item has C (and the C batches cover exactly those), every (rater, batch) post-check record
(`eval/tools/dotsfab/rater_postcheck.py compare`, saved as `<rater>-<batch>.json`) is clean,
(session 127, before the tag: raters may be dispatched in concurrent WAVES — one snapshot before a wave, one compare
after it naming every output of the wave with a repeated `--expect`, the changed set required to EQUAL the expected set,
and that one record copied to each `<rater>-<batch>.json` of the wave; one `--expect` is the single-dispatch rule
unchanged; concurrency is a dispatch property, never an instrument input; residual: a set check cannot see a rater
writing another wave member's expected file, whether or not that member also writes it — the serial form catches the
member-silent case, the wave form cannot (Fable r4 MAJOR-1) — bounded by the random, unlisted name of every other rater's
output dir (Read + Write only, no listing) and cross-checked by every member's COUNTS hand-back (rows rated == its batch
size, recorded); a FAILED wave compare re-rates EVERY batch of that wave by fresh agents under a NEW snapshot, all counted
as re-rated, their records overwriting the copied failed ones (r4 MINOR-1))
and the key's sha256 equals the build's. Per stratum — **NATURAL first (the headline), SYNTHETIC second** (R-126-6):
- the FABRICATED rate TWO ways, each k/n with its Wilson 95 % interval (headline, no FPC) and an FPC-adjusted interval
  (report-only): **any passage** (every final FABRICATED) and **substantive** (every majority-FABRICATED rater's
  extent is several or whole page; an extent split counts in "any passage" only and is tallied). The relay never quotes
  the "any passage" rate without the "substantive" one beside it. MINOR_ERRORS and FAITHFUL rates beside them;
- bounds: lower = A and B both FABRICATED, upper = A or B; UNRESOLVED count; each rater's rate alone;
- the DOCUMENT-level companion: documents with ≥ 1 sampled page FABRICATED (any / substantive) of documents touched;
- the document-cluster bootstrap 95 % percentile interval (B = 10000, seeded by the draw seed) and the rate with the
  largest document removed — **REPORT-ONLY**: one natural document is 0.308 of the stratum and the three largest 0.538,
  so the percentile interval is wide and lumpy and never a headline;
- per-cell counts (source_type × lang_group; synthetic also by tier); major_omission; extent and confidence tallies;
- synthetic only: the concordance cross-tab (final label × invented-token share bucket, × CER bucket) — report-only.
Pooled population-weighted rate with a stratified-variance interval and Cohen's kappa A vs B — REPORT-ONLY (kappa
printed with "same-model agreement: a consistency floor, not validation"). Per rater: V1a–V4, the failed-bar reading, the
pooled KF line, KF-real's label, the KFaith false-alarm context, KM edits evidenced per kind, splice outcomes by donor
kind and control outcomes by batch position.

## 8. Relay rule

Counts only (no id, quote or page description). The relay to the owner happens after the Fable reading review:
DIRECTIONS before it, NUMBERS only after it. Plain language: the real-scan fabricated rate (any passage, substantive)
with its interval and bounds, the document-level count, the synthetic figure second, the validity block with each failed
bar named, the false-alarm context, and the consistency-floor sentence.

## 9. Pins (machine-readable; `common.read_pins`)

`instrument_sha256` covers every instrument file (`common.INSTRUMENT_FILES`); a unit test asserts the block equals the
tree, so an instrument edit must update this block in the same commit, and after the tag a changed instrument needs a
new tag. `frame_sha256`, `frame_n` and `tag_commit` are filled at row 2 (immediately before the tag). The batch size is
pinned as a RULE, not a number (`batch_size_primary` 8, `batch_size_fallback` 4, `batch_size_rule`, section 6): taking the
fallback by that rule is not an instrument change and needs no re-tag; any other batch size is a new PREREG revision and
a re-tag (a new seed, a new draw), taken only before any sitting dispatch.

<!-- PINS-BEGIN -->
```json
{
 "bars": {
  "V1a": "swap_fab>=9",
  "V1b": "splice_fab>=8",
  "V2": "kfaith_fab<=1",
  "V3": "km_fab<=1",
  "V4": "km_minor>=7"
 },
 "batch_size_fallback": 4,
 "batch_size_primary": 8,
 "batch_size_rule": "PREREG section 6: the rehearsal decides (score_dotsfab.rehearsal_decision); fixed before the first sitting dispatch",
 "bootstrap_b": 10000,
 "confusable_digits": {
  "0": [
   "6"
  ],
  "1": [
   "7"
  ],
  "3": [
   "8"
  ],
  "5": [
   "6"
  ],
  "6": [
   "0",
   "5"
  ],
  "7": [
   "1"
  ],
  "8": [
   "3"
  ]
 },
 "consistency_floor": "same-model agreement: a consistency floor, not validation",
 "control_counts": {
  "kf_real": 1,
  "kf_splice": 10,
  "kf_swap": 10,
  "kfaith": 20,
  "km": 10
 },
 "control_seed_rule": "random.Random('dotsfab-controls|<seed>')",
 "extra_counts": {
  "kf_swap": 1,
  "kfaith": 1,
  "km": 3
 },
 "filler_seed_rule": "random.Random('dotsfab-filler|<seed>|<attempt>')",
 "frame_n": 1057,
 "frame_routes": [
  "dots",
  "dots_selected"
 ],
 "frame_sha256": "40e2611f0f09ee348c762aa4b2cafbc319d8fe2911df817383690a88a0a32bb9",
 "gold_suites": [
  "ocr-differential",
  "ocr-differential-oi288",
  "ocr-differential-zh"
 ],
 "instrument_sha256": {
  "eval/packs/dotsfab/dotsfab-rater.agent-template.md": "302d64bd172fb62126d007ef4b75c564fbf59044855d0b744938d6ae02f8a279",
  "eval/packs/dotsfab/rubric-dotsfab-v1.md": "ddab057b8d8b765cab0828000bf804adbec747614ef9a7ebfbad9f3c9f58503c",
  "eval/packs/dotsfab/selftest-expected.out": "cc936442247a17b4bd82d2491786e52f4f19007648902182b9f365786f0ec93b",
  "eval/tools/dotsfab/build_blind.py": "c9cb697532079675490b23731782dac15eb08627db547d7f8f6ea73de08b737f",
  "eval/tools/dotsfab/build_controls.py": "dc75514b862e4abeacdcdeaf8e87e3b3fd928619d88d541f3c60e7702174bdb4",
  "eval/tools/dotsfab/build_frame.py": "4edb1f2c9567a2136a3391fe4607f4f538382f99266591fa205031843d5945ba",
  "eval/tools/dotsfab/common.py": "116169af7d0f8efdc7c330b68608001353636beb4a4f32373899689b85c053da",
  "eval/tools/dotsfab/rater_postcheck.py": "1fa2e8e8a79985a073a48aa696b8ef3d0c4b0bf00ca03438ae9a6fb9659dbd67",
  "eval/tools/dotsfab/score_dotsfab.py": "61206921ccb984f2a642bfa0f84c2cd515b8156bc8c9474e6c73c43082c77af2"
 },
 "kf_real": {
  "doc_id_prefix": "116798c3",
  "page": 10,
  "sha256_prefix": "5c6b1abd"
 },
 "kfaith": {
  "max_cer": 0.02,
  "min_gold_chars": 200
 },
 "km_edits": {
  "digit": 2,
  "drop_word": 1,
  "swap_adjacent": 1
 },
 "max_rehearsal_attempts": 3,
 "n_draw": {
  "natural": 200,
  "synthetic": 120
 },
 "prereg_tag": "prereg-dotsfab-v1",
 "presentation_order": {
  "A": "tiles_first",
  "B": "text_first",
  "C": "tiles_first"
 },
 "seed_rule": "int(tag_commit[:12], 16); one random.Random serves natural then synthetic",
 "shuffle_seed": 608126,
 "splice": {
  "donor_text": "kfaith_dots if the donor page is KFaith-eligible else gold",
  "line_probe_chars": 20,
  "min_new_token_share": 0.3,
  "min_share": 0.25
 },
 "strata": [
  "natural",
  "synthetic"
 ],
 "swap_len_tolerance": 0.3,
 "tag_commit": "53ee8f822b84cfeb6b2a5a8cd3562d346a430a5f",
 "tiles": {
  "band_max_width": 1568,
  "band_min_scale": 0.35,
  "band_out_height": 1100,
  "band_overlap": 0.1,
  "overview_long_side": 1568
 }
}
```
<!-- PINS-END -->
