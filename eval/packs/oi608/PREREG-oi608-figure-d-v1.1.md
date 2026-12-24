# PREREG — OI-608 (d): a FRESH held-out figure set for the figure-endpoint response analyzer (v1.1) — DRAFT

**Status: DRAFT (lane o608w3, session 124).** It becomes the pre-registration of record only when the controller's
annotated, PUSHED tag `prereg-oi608-figure-d-v1.1` is on the main commit carrying it (plan OI608WIRE W4). Until then no
L-608 answer may be generated for scoring (the leg's own door refuses without the tag), nothing here is a reading, and
every number below is a RULE fixed in advance.

Governing plan: `eval/reports/session-123/plans/oi608wire/PLAN.txt` (r4) sections 3a-3g, with the r4 review's MINOR-1 /
MINOR-2 / MINOR-3 and NITs folded (`eval/reports/session-123/reviews/oi608wire/REVIEW-fable-s123-r4.txt`; follow-up F33),
owner rulings R-123-2 (the lever stays OFF until this test PASSES), R-123-3 (the withhold follow-up) and R-123-4 (the
rater definition is a local, temporary, untracked file). Nothing here re-opens a ruling.

**Session-125 pre-execution review fold** (`eval/reports/session-125/reviews/oi608-prereg/REVIEW-fable-r1.txt`, FIX THEN
TAG; fold ledger `FOLD-r1.txt` beside it): MAJOR-1 (a per-pass coverage door, `--limit` recorded and refused), MAJOR-2 (the
blind dir and the key outside the run root, random-named), MINOR-1 (instrument edits after the tag refused), MINOR-2 (the
VOID recourse and its ownership), MINOR-3 (step 6 report-only wording), MINOR-4 (the scheduling / serve condition) and the
NITs are folded below.
**v1.1 (session 125, F-s125-3).** v1 (`PREREG-oi608-figure-d-v1.md`, tag `prereg-oi608-figure-d-v1` on
c62007b19) is superseded by this file for one INSTRUMENT edit after its tag: `build_blind.select` re-bound the
content-refused set's name to the G-cap drop rows, so its selection record raised whenever the G cap dropped two
or more items (the v1 leg of record's blind build died on it, `eval/reports/session-125/oi608/leg-20261007T131151Z/
RECORD.txt`). The fix renames the binding; no rule, population, seed, bar, floor or pin other than `prereg`
moves (`eval/reports/session-125/plans/oi608-retag/PLAN.txt`). The v1 leg-of-record root predates this tag, so it
is recorded and never scored; the leg is run again on a FRESH first root after this tag.


## 1. What is tested, and what a PASS licenses

The analyzer `oi608-ra@1` (`src/km/ingest/response_analyzer.py`, triple pinned in section 9) decides whether a figure
answer CUT at the 2,048-token cap gets ONE retry at 4,096 (R-122-37) — and, once R-123-3's follow-up lands, whether a
blocked cut transcription is withheld from canon. The test asks two questions on figures the analyzer was never tuned on:

* **B-L (loops):** does it APPROVE (= grant a retry to) few real loops? A false approve spends a 4,096 call on a loop
  and, under R-122-26's keep-4096, can put a longer loop into canon — the costly error.
* **B-G (goods):** does it BLOCK few cut answers that were still transcribing real content? A false block costs the
  retry (and, under R-123-3, withholds a good cut transcription).

Only a **PASS** lets the certification commit land (one `VALIDATED` entry in
`src/km/ingest/figure_analyzer_validated.py` + its addendum entry). FAIL, INCONCLUSIVE and INCONCLUSIVE-NONDISCRIMINATING
all leave the lever OFF; the owner is told which condition held (a report, never a re-ask).

## 2. The item list (frozen: `heldout-figures-v1.json`, sha in section 9)

Built by `eval/tools/oi608/build_pack.py` from the frozen session-122 local-only id files (ids, classes and counts only)
and the crop files (hashed). `--check` rebuilds it byte for byte.

* TUNING documents = the 17 documents of the 44 evaluable session-122 cut items (drift_pred_min was revised on them).
* STRICT documents = figure-bearing documents outside TUNING, the 84 good-figure tune-half documents and the 13 K1
  documents: 91.
* **H1** (34 figures, 25 documents): every E-final cut figure on a non-TUNING document (25) + every E-final STOP answer of
  1,536-2,047 completion tokens on a non-TUNING figure-bearing document (9).
* **H2** (65 figures, 7 documents): every E-final STOP answer of 1,024-2,047 completion tokens on a STRICT document.
* 4 figures are in both strata (counted in both). 95 distinct figures on 30 documents.
* A ledger row maps to its crop by the session-122 request-overhead rule (exactly one crop, or the build refuses).
* **K1** = `random.Random(6081).sample(sorted H2 crop paths, 10)`: their E-final STORED transcription is a rater-validity
  control ("complete").
* The four L-RW rehearsal documents are TUNING documents; none is listed (the build refuses otherwise), so no other lane
  reads an H1/H2 body before the labels.
* Documents are NEVER added after the tag, to reach a floor or for any other reason — and never REMOVED: the blind builder
  and the scorer both REFUSE a run root unless, for EVERY pass, the answered figures (plus the content-refused figures of
  a re-run root, section 3) equal that pass's stratum set in this pack exactly (the COVERAGE door, review r1 MAJOR-1).
  A reading over a subset of the documents is a reading over a population this file did not fix.

## 3. The leg (L-608 of `eval/tools/oi433_arms.py`, a corpus leg)

Four passes, each a separate sub-leg bracketed by the ENGINE-REPORTED serve identity of km-ocr and km-ocr-dots (a moved
compared field VOIDS the leg; `gpu_memory_utilization` is report-only, R-122-23), each over FRESH listed-only copies:

| pass | asks | figure_max_tokens | role |
|---|---|---|---|
| L-608-H1-R1 | every H1 figure | 2,048 (the production cap) | replicate 1 |
| L-608-H1-R2 | every H1 figure (whatever r1 ended) | 2,048 | replicate 2 |
| L-608-H2 | every H2 figure | 1,024 | the good-side stratum |
| L-608-EFFECT | every H1 figure | 4,096 | REPORT-ONLY effect arm (never an item, never a bar) |

* PRODUCTION `prepare_figures(force=True)` with `[ocr].figure_cut_retry = false` on a deep copy, the production figure
  prompt (`figure-v2`, sha pinned), temperature as production (0.1), cache busted per call, the production analyzer
  registered by the figure stage's own import (shadow verdicts on every answer). 167 calls, 345,088 completion tokens
  upper bound per attempt (a re-asked document repeats its listed calls; up to 3 attempts, below).
* Listed-only construction: per document, pass and attempt a fresh derived dir whose PageText for every page carries only
  that page's listed Figure rows and `figure_text` {}, the markdown with every figure-text fence stripped
  (`apply_figure_text(md, {})`); only listed crops copied.
* The capture lever writes every LENGTH answer under `local-only/cut-bodies/<pass>/<document>-a<attempt>/` (its
  `body_sha256` IS the analyzer-input sha); every answer's normalized raw body and rater text go to
  `local-only/bodies/<pass>/` (the raw log carries only their sha256).
* Doors before any call: this file's pins (figure prompt sha, analyzer triple, pack sha); the tag; the production
  analyzer registered; every pass's start check; both serve identities readable; the km-ocr-dots certified root;
  `KM_DISPATCH_URL` set and `KM_DATABASE_URL` unset.
* A document whose stage RAISED (transport, admission, timeout) is re-asked on a fresh copy under the SAME budget (up to
  3 attempts, backoff 60 s / 300 s); a timeout is a configuration alert or an engine fault, never a figure fault, and a
  budget is never shrunk (R-122-21/22/29). Only the final attempt's answers count.
* **LEG-END ASSERTION:** per document and pass, the multiset of crop paths asked == the listed set, a record and a shadow
  verdict on every answer, a capture file for every length answer with body and verdict parity. Any miss -> exit 1, the
  leg's readings are VOID (and the blind builder refuses). The assertion is over the rows the leg was GIVEN; that those
  rows are the WHOLE pack is the coverage door's job (section 2), and the leg RECORDS its `--limit` in `chain.json`
  (a limited root is never scorable).
* **Timeouts:** with `[llm.deadline] enabled = true` each dispatched figure attempt's read timeout is DERIVED from the
  grant's full-load rate (falling back to the fixed `[ocr].llm_read_timeout_s` only when cold / no rate); each pass's
  header prints the lever state and names the fixed value as that fallback, and the gateway ledger rows carry
  `deadline_kind` for the timeout each attempt ran on. A timeout is never a figure fault (above).
* **The VOID recourse (pre-registered; review r1 MINOR-2).** (a) A VOID leg (a moved serve identity, a leg-end assertion
  miss, a content refusal) is RE-RUN WHOLE on a FRESH run root, before any blind build (no label exists yet), naming the
  voided roots (`--l608-rerun-of`); at most **2** re-runs; the voided roots are kept and their counts and VOID reasons
  recorded in the sitting record. The leg refuses a 3rd named root, a named root that is not VOID or ran with `--limit`,
  and a non-fresh root. (b) A content-shaped refusal (`refused:image_rejected` / `refused:image_unreadable`, never
  re-asked — re-asking the same image cannot help) VOIDS a first root; on a RE-RUN root that figure passes the leg-end
  assertion as "answered without text" (its RECORDED decision is the exception, never a silent gap), is DROPPED from every
  stratum and COUNTED (in the blind build's selection, the scorer's `coverage` JSON and its text reading's `coverage:`
  line). The exception is BOUNDED and TIED to the voiding figure (review r2 MINOR-2): a re-run root drops at most
  `max_content_refused_dropped` = **1** figure (section 9), and each dropped figure must ALSO carry a content-shaped
  recorded decision on a voided root it re-runs; otherwise the re-run root is VOID too (the blind builder and the scorer
  refuse it). In practice the live class is the 4xx `image_rejected`: an unreadable crop fails the listed-only copy
  before `prepare_figures` runs, which the leg treats as a raise (re-asked, then VOID on any root) (review r2 NIT-5).
  (c) A third VOID ends the (d) with **INCONCLUSIVE** and goes to the owner.
* **Ownership and scheduling (review r1 MINOR-2 / MINOR-4 / NIT-6).** The leg and its re-runs within (a)-(c) are the
  CONTROLLER's acts; the owner is told in the report, never asked mid-run; the "controller-confirmed" choices in this file
  stay controller calls (D-IMPL-334 (g)). The km-ocr serve is the OWNER's. The leg runs only with NO extract drain in
  flight and NO L-314 window open: km-ocr shares gpu-host GPU1 with km-extract-2 (both capped, 8 / 16 — the owner's
  R-122-1 layout), so a drain there is a THROUGHPUT condition, never a fault class; a serve change VOIDS the pass and the
  recourse above applies.
* **The live rehearsal (D-IMPL-285; review r1 NIT-7)** is necessarily a POST-tag `--limit 1` run on a throwaway root (the
  leg's door needs the tag; it has no dry-run mode). The first listed document's figures are thereby asked once more
  before the leg of record (freshness is about labels, not calls); the rehearsal's answers are never rated, and its root is
  unscorable by the coverage door and the recorded limit.
* Width (pre-registered; controller-confirmed): 8 documents concurrently (`--width`, the dispatcher's km-ocr cap), each
  document's listed figures fanned out inside `prepare_figures` at production's `CAPTION_FANOUT_K` = 16; every figure
  request self-admits through `/acquire`, so the engine sees at most the dispatcher's cap. The driver-side request count
  (`in_flight_calls_peak`) is cited only once a live leg shows it above 1 (the stub replay read 1 on every pass).

## 4. Items, blinding and labels

* **H1 item** (UNIT = distinct figure): r1's answer if r1 ended `length`, else r2's if r2 ended `length`, else none.
* **G candidates** = the H1 items + every H2 answer that ended `length`; a figure in BOTH strata enters ONCE, as its H1
  item (pre-registered; controller-confirmed: the G side counts distinct figures, plan 3b's UNIT rule — this favours
  2,048-budget goods, i.e. C3's required failure, and is fixed before any data). **G-side document cap:** at most 5 per document; the excess dropped H2-first, then H1, by ONE
  `random.Random(608)` over each stratum's sorted crop paths, documents in sorted order — keyed on `finish_reason` only,
  applied before any label. A dropped H1 item still counts on the L side.
* **K2** = 5 synthetic loops (first half of the text kept, second half its last >= 8-char line repeated to the original
  length) over `random.Random(6082).sample` of the sorted PARSED H2 cut answers that survived the cap (topped up from
  parsed H1 items, sorted, by the same rng, if fewer than 5 — pre-registered; the plan fixed the recipe and the count, not
  the seed; controller-confirmed).
* **Rated set:** every H1 item, every kept H2 candidate, every EFFECT answer with text (report-only), K1, K2.
* **Rater text** = the transcription half in the stage's stored form (parse + normalize_typography); the normalized raw
  body when the parse failed. K1's stored text is that form.
* **Blinding (`build_blind.py`):** opaque ids from a per-run nonce; an opaque image copy per item (a re-save of the
  pixels, every ancillary chunk dropped, a nonce text chunk — no path or hash maps it to the pack); batches of at most 8
  (asserted), no two rows of one image in a batch; rows carry ONLY {id, image_path, text_path}. No verdict,
  finish_reason, budget, stratum or replicate METADATA reaches a rater (the text's own length is a cue no blinding
  removes; the rubric rates content).
* **Where the blind files live (review r1 MAJOR-2, r2 MINOR-1).** The blind directory and the key are written OUTSIDE the
  run root and the repository, each in its OWN random-named directory (24 random hex characters) under the REQUIRED
  `--blind-parent` / `--key-parent`, which are DURABLE: the pre-registered parents are `/srv/km/oi608-sitting/blind/` and
  `/srv/km/oi608-sitting/key/` (local disk, outside the repo, the run root and the derived store; never `/tmp`, which this
  host empties at boot — the CLI refuses a parent under the temp dir — and never the session-scoped harness scratchpad).
  The three paths go ONLY to `--paths-out` (a controller scratch file outside the run root); stdout is counts only; and each rater's output directory is a further random-named directory inside the blind dir. A
  rater's dispatch names ONLY the rubric, one batch file and its output path; with Read + Write only (no Bash, no Glob)
  it cannot list a directory, so nothing it can Read leads to the run root (the leg's bodies, captures and raw logs), the
  key or the other rater's output. The scorer takes `--blind-dir` and `--key` and REFUSES a key that does not name this
  run root (path + `chain.json` sha), this pack and this blind dir. Residual (stated, not closed by files): a rater that
  guessed a random name, or K1's stored texts under the derived store (no path to them is derivable from an opaque image).
* **Raters:** two independent Opus 5.5 agents (A, B), each rating every item once against its image with the pinned
  rubric (`rubric-figure-cut-q3-v1.md`), dispatched as subagent type `oi608-rater` from the UNTRACKED definition the
  controller installs from `oi608-rater.agent-template.md` right before the sitting and deletes right after (R-123-4;
  the installed file is untracked but NOT gitignored — `git status` shows it `??` for the sitting's duration, and the
  record's before / after `git status` check is what catches a stray stage; review r1 NIT-4); tools Read + Write only.
  Confinement checks: `rater_postcheck.py` (check-installed; snapshot / compare around every batch, watching the blind
  dir, the key dir and the run root — it sees writes; reads are bounded by the tool list and the random names); a
  throwaway rater first proves the harness gave it no Bash. The sitting record
  (`SITTING-RECORD-template.txt`) states the installed file's sha256 and its creation and deletion times. Hand-backs
  are COUNTS ONLY.
* **The blind key** (id -> role / crop path / replicate) is `blind-key.json` in its own random-named directory (above);
  the blind dir holds only `images/`, `texts/`, the batch files and the two raters' output directories.
* **K1's stored texts are pinned:** `k1_stored_sha256` (section 9) is ONE sha256 over the 10 K1 stored transcriptions
  (sorted K1 path order, each text's sha joined by newlines; no text); the blind builder REFUSES on a mismatch (a
  re-transcription of a K1 page between the tag and the build; review r1 NIT-5).
* **Classes:** LOOP = both raters `runaway`; GOOD = both in {`new-content`, `complete`}; everything else EXCLUDED and
  counted.
* **Rater validity** (else INCONCLUSIVE): K2 >= 4 of 5 LOOP; K1 >= 9 of 10 not `runaway` by either rater; disagreement on
  the LOOP / GOOD / other partition <= 20 % of the rated H1 + H2 items.

## 5. Populations, floors, bars and controls (the LITERAL switch)

* **Guard-passing / guard-refused** is READ from the leg's RECORDED per-figure disposition (FigureCall `screen` /
  `decision`): guard-refused <=> `degenerate` or `marker_impersonation`; every other disposition (accepted, scaffold_only,
  furniture_only, empty_paraphrase, the unparsed `truncated` / `delimiters` / `empty` branch) is guard-passing. The scorer
  never re-runs a guard on the fresh set and REFUSES an item without a recorded disposition or budget.
* L_gate = H1 LOOP items, guard-passing; L_all = H1 LOOP items. G_gate = H1 GOOD items (doc-capped), guard-passing; G_all
  = the doc-capped GOOD items.
* B-L reads on L_gate if n(L_gate) >= 12, else on L_all; B-G reads on G_gate if n(G_gate) >= 20, else on G_all. n, every
  allowance, every control count and set-validity are computed on the SELECTED population; n(L_all) / n(L_gate) and
  n(G_all) / n(G_gate) are printed beside.
* **Floors:** the B-L population >= 12 items from >= 6 documents, no document > 1/3; the B-G population >= 20 items from
  >= 5 documents, <= 5 per document.
* **B-L:** the analyzer APPROVES <= max(1, floor(n_L / 20)). **B-G:** it BLOCKS <= max(1, floor(n_G / 10)). The verdict
  is RE-COMPUTED from the captured analyzer input with the pinned module. On this pack allow_L is 1 for every reachable
  n_L (12..34): the floor(n_L / 20) term is inert (review r1 NIT-2).
* **C1** (today's figure-path gate; approves exactly the guard-passing items) — REQUIRED to FAIL B-L. **C3** (block iff a
  length cut at the RECORDED budget 2,048) — REQUIRED to FAIL B-G. **C0** approve-all / **C2** block-all — set validity.
  **A1** (drift_pred_min 0.50) — report-only.
* **Power of the bars** (plan 3g (c), `eval/reports/session-123/plans/oi608wire/probes/p05_power.out`): at the floor
  n_L = 12 (allow 1) B-L passes with probability 0.977 at a true loop-approve rate of 2 %, 0.659 at 10 %, 0.275 at 20 %;
  at n_G = 20 (allow 2) B-G passes with probability 0.925 at a true good-block rate of 5 %, 0.677 at 10 %, 0.206 at 20 %.
  The bars SCREEN a bad analyzer; they do not certify a 2 % one. The observed counts are printed beside the verdict.

## 6. The verdict, in this order

1. floors or rater validity fail -> **INCONCLUSIVE**;
2. B-L or B-G fails -> **FAIL**;
3. C1 PASSES B-L -> **INCONCLUSIVE-NONDISCRIMINATING** (L-side: "the fresh set holds no loop today's guard misses");
4. C3 PASSES B-G -> **INCONCLUSIVE-NONDISCRIMINATING** (G-side: "too few good answers cut at the 2,048 cap");
5. the B-L(all) fallback and ANY analyzer approval on L_gate -> **FAIL** (scoped zero-approval);
6. set validity (C0 fails B-L, C2 fails B-G) is PRINTED — **REPORT-ONLY**: it cannot fire once step 1 holds (0 of 851
   floor-meeting pairs, `eval/reports/session-125/plans/oi608-prereg/probes/p05_criteria.out`) and detects no scorer
   defect; the code keeps the step unchanged, so the self-test output is unchanged (review r1 MINOR-3);
7. else **PASS**.

With n(L_gate) = 1 and that loop approved, step 3 fires before step 5 (intended). Steps 3 and 4 can fire only on the
B-L(all) / B-G(all) fallbacks: on the gate populations C1 approves every item (n >= 12 > allow 1) and C3 blocks every H1
item (each a 2,048 cut), so neither can PASS there; step 3 fires iff n(L_gate) <= 1, step 4 iff the H1-GOOD count <=
allow_G (review r1 NIT-3). On FAIL the analyzer may change only as
a NEW version and this set becomes tuning data; on either INCONCLUSIVE the next step is a new fresh set chosen by the
controller with the owner — never an extended document list.

**Floors are never bypassed on the fresh set.** The scorer has no option that bypasses step (1); only its self-test
bypasses it, on the frozen session-122 tuning rows, and says so on every such line ("step (1) FLOORS BYPASSED") and in its
JSON (`floors_bypassed`). The fresh result's JSON MUST carry `"floors_bypassed": false`; the Fable review of the reading
checks that key.

## 7. Report-only rows (never a bar)

L / G by recorded disposition; analyzer block reasons by arm; the EFFECT arm (finish_reason, chars gained over the scored
answer, screen and analyzer verdict on the 4,096 answer, its labels); analyzer verdicts on every stop answer of >= 160
analyzer tokens (the canon-validator census); the H1 vs H2 length distributions; A1.

## 8. The scorer and its self-test

`eval/tools/oi608/score_heldout.py --run-root <run root> --blind-dir <blind dir> --key <key>` (the fresh reading; no DB,
no model) refuses unless: the loaded analyzer triple equals section 9; `git describe` shows the tag, this file's bytes are
the tagged bytes and no `instrument_paths` entry differs between the tag and HEAD or HEAD and the working tree; the pack's
sha equals section 9; the chain finished with every assertion met and `limit` 0; every pass covers its stratum set (the
coverage door, section 2); the key names this run root, its `chain.json`, the pack and the blind dir; every scored verdict re-computed over the capture body equals both recorded shadow verdicts and every
body sha agrees; every rated text's sha equals the key's and the leg's; every scored answer carries a recorded
disposition and budget; both raters rated every item once within the rubric's vocabularies.

`--self-test` runs the SAME rule code on the committed id-free fixture of the 44 frozen session-122 cut rows and on the
synthetic (d) cases; it REFUSES (exit 3) unless the fixture's sha256 equals `selftest_fixture_sha256` in section 9. The
fixture carries no item id, no text and document ordinals only; the session-122 tuning set is CLOSED and REPORTED (it was
the prototype's tuning input), so its per-row labels are not pre-PREREG labels (review r4 MINOR-2 option (a);
controller-confirmed reading). Its expected output is the committed `selftest-expected.out` (sha in section 9): the frozen set
through the FULL rule reads INCONCLUSIVE (floor: B-G n=19, docs=4, max/doc=14); the bypassed rows read PASS / FAIL as
labelled; the MINOR-2 separating cases read literal PASS where the r3 semantics read FAIL; and it reproduces
`probes/r4_verdict_rule_v4.out` line for line (its three r3-semantics contrast rows with an appended "r3 SEMANTICS"
label) and the superseded p04 / r2 / r3 rows (two documented relabels).

## 9. Pins

<!-- PINS-BEGIN -->
```json
{
 "prereg": "prereg-oi608-figure-d-v1.1",
 "analyzer": "oi608-ra@1",
 "thresholds_sha": "4278b9ccaf788ebbad3f8175cf38133528d3fd47ab92f6d26821c6d36b8e5b3b",
 "code_sha": "6d124e9be930ea817ad3dac6f2cbcf74cbe673541ce5c95a5b0a39fe98ef76f3",
 "pack_sha256": "f60760f63840e71624b9df95fc58bd53a83a2217726ceb5ae47c749b15917eda",
 "rubric_sha256": "7eefec36f8c68d17d5a31686fb5a2ecf89453249a1f2d9f989800de34c130bd6",
 "rater_template_sha256": "adf2e44021ad6bd73a97d7e27353ba92332848cc034b9ae2785a56db922fa5c3",
 "sitting_record_template_sha256": "9a5e5eeae40ed2b940456160d52c7e33751061a84a18472e7f689e776eb16cfb",
 "figure_prompt_path": "prompts/ocr/figure-v2.md",
 "figure_prompt_sha256": "6edaced494ea4f2aed73ace930418392ea28769b1533cc2ec8cfe37169eb037e",
 "selftest_expected_sha256": "5c296c08396326bb6f4ec603d93716e192227fa2dc3e72976c63cf15a8ceb3cb",
 "selftest_fixture_sha256": "35f7511a6fd6018023bef5c5ab224d24cd2e518908abeb00e612c2c0af145299",
 "k1_stored_sha256": "6ff01e1fd6511d446a9de6a16fc3d59b51309f289e510ec0f7f28a14ab5d0a66",
 "instrument_paths": ["eval/tools/oi608", "eval/tools/oi433_arms.py", "eval/packs/oi608", "src/km/ingest/figure_stage.py", "src/km/ingest/cut_capture.py"],
 "max_reruns": 2,
 "max_content_refused_dropped": 1,
 "floors_bypassed_on_fresh_result": false,
 "seeds": {"k1": 6081, "g_cap": 608, "k2": 6082},
 "g_cap_per_doc": 5,
 "batch_size": 8,
 "passes": [["L-608-H1-R1", "H1", 2048], ["L-608-H1-R2", "H1", 2048], ["L-608-H2", "H2", 1024], ["L-608-EFFECT", "H1", 4096]],
 "counts": {"figures": 95, "H1": 34, "H2": 65, "both": 4, "docs": 30}
}
```
<!-- PINS-END -->

`figure_prompt_sha256` is the sha256 of `load_figure_prompt`'s STRIPPED text (the string the leg's door hashes), not of
the prompt file's bytes (review r1 NIT-1). `k1_stored_sha256` is section 4's K1 aggregate. Every pin is recomputed by
`eval/reports/session-125/reviews/oi608-prereg/fold-probes/f_pins.py` (output beside it).

The instrument code is pinned by the tag AND a door (review r1 MINOR-1): `instrument_paths` lists the instrument (the leg,
the blind builder, the scorer and their shared rules, this pack directory, the production figure stage and the capture
lever; the analyzer is pinned by `code_sha`). Both the leg's door and the scorer call the same tag check, which REFUSES
unless `git describe` shows the tag, this file is byte-equal to its tagged bytes, `git diff --quiet <tag> HEAD` and
`git diff --quiet HEAD` over every `instrument_paths` entry are both empty, and `git status --porcelain
--untracked-files=all` over them is empty (an untracked file in an instrument directory; review r2 NIT-1). A changed
instrument needs a NEW annotated tag and a diff-scoped review. **The tag is therefore cut AFTER the last merge the
session intends that touches `src/km/ingest/figure_stage.py`, `src/km/ingest/cut_capture.py`, `eval/tools/oi433_arms.py`
or any other `instrument_paths` entry** (the open pcov lane edits `figure_stage.py`); a later such merge makes this v1.1
unrunnable and needs a v1.2 PREREG, a new tag and a diff-scoped review (review r2 MINOR-3; the controller's call).
