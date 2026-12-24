# OI-608 figure-cut checker — PRE-REGISTRATION v2 (pair A, the V608 figure-only held-out run)

Tag: `prereg-oi608-figure-d-v2` (annotated; cut by the CONTROLLER at plan step C4 — after V1 / V2 / V3 are merged and the
two triple placeholders below are filled by `score_v608.py fill-triple`, BEFORE the first held-out call of C6).
Plan of record: `eval/reports/session-128/v608/PLAN.txt` r1 (lane V608) with its Fable plan review r1
(`eval/reports/session-128/v608/REVIEW-fable-r1.txt`, READY WITH NITS 0/6/7). Supersedes v1.1 for the V608 run only; v1.1
and its self-test stay as they are (`eval/tools/oi608/score_heldout.py --self-test` is unchanged).
Rulings fixed by the owner and NOT re-opened here: pair A (R-128-7 (1), confirmed R-128-8: pass at 5 % approved loops, fail
at 15 %; blocked genuine cuts fail at 25 %); the acquisition and the 200-cut-document stop (R-128-7 (2)); Q3 = 0.40, the
analyzer `oi608-ra@3` shipped before the run (R-128-7 (3)); the practical limit <= ~12,000 model calls and <= 2 sessions
(R-128-7 (5)); model-only rating (R-127-8); one call per ITEM CHECKED (R-128-2). The OWNER decides the consequence of the
reading (certify, keep the waiver, change the analyzer, or turn OI-608 off); there is NO automatic certification commit.

## 1. What is measured

The analyzer (`oi608-ra@3`, pinned by its triple) decides, for a FIRST-CALL figure answer cut at the 2,048-token budget
that passed the existing guard (screen None), whether to APPROVE a retry at 4,096 or to BLOCK it. Two error rates:

* **B-L** — the share of genuine LOOPS (degenerate, runaway tails) the analyzer APPROVES. Pass line 5 %, fail line 15 %.
* **B-G** — the share of genuine GOOD cuts (real content cut by the budget) the analyzer BLOCKS. Fail line 25 %.

## 2. The items (the blind builder, `eval/tools/oi608/v608_blind.py`)

* Source: the leg L-608V's capture files `<run root>/local-only/cut-bodies/<doc id>/<doc sha256>-p<figure stem>-figure-2048.json` (lane V2's layout).
  An item is a capture whose RECORD is `call` figure, `completion_budget` 2,048, `finish_reason` length, `screen` None.
  A retry re-cut at 4,096 (`-figure-4096.json`) is NEVER an item (review NIT-3). Guard-refused cuts are not rated.
* At most **9** items per document (`rate_per_doc`), drawn by `random.Random("6085:<doc sha256>")` over the sorted
  capture names — keyed on file names only.
* Text = the rater-text form of the captured body (`heldout_common.rater_text`); image = the figure PNG the leg asked,
  re-saved opaque. Opaque ids from a per-key nonce; the key lives outside the run root and the repository.
* Controls, added ONCE (the first build holding >= 5 parsed items) and mixed in: **K1** = the 10 K1 figures of
  `heldout-figures-v1.json` as STORED (pin `k1_stored_sha256`; "right" = not runaway); **K2** = 5 synthetic loops
  (`heldout_common.k2_loop`) over parsed items drawn by `random.Random(6082)` ("right" = runaway).
* Batches of at most **15** rows, no image twice in a batch, rows `{id, image_path, text_path}` only.

## 3. The labels (model-only, R-127-8)

1. Raters **A** and **B** (agent type `oi608-rater`, `claude-opus-5-5`, Read + Write only, the q3 rubric
   `rubric-figure-cut-q3-v1.md`) rate every item blind. `item_class(A, B)`: LOOP = both runaway; GOOD = both in
   {new-content, complete}; else EXCLUDED (leaves both populations).
2. Rater **C** (a FRESH dispatch of `oi608-rater`) rates every item whose A/B class the analyzer CONTRADICTS (a LOOP it
   approves, a GOOD it blocks). C's class (runaway -> LOOP, complete / new-content -> GOOD, redundant -> EXCLUDED) replaces
   the A/B class when it AGREES with the analyzer (approve <=> GOOD, block <=> LOOP).
3. The **Fable adjudicator** (agent type `oi608-adjudicator`, `claude-fable-5-1`, Read + Write only, the same rubric) rates
   every C item whose C class does NOT agree with the analyzer; its class is FINAL. It also rates the 15 controls once,
   mixed in (its calibration — REPORT-ONLY). C and the adjudicator see only `{id, image_path, text_path}`: blind to the
   analyzer and to every other label.

## 4. The verdict rule (`eval/tools/oi608/score_v608.py`), in this order

Populations: FINAL LOOPs capped at **4** per document and FINAL GOODs at **5** per document (`random.Random("6084:L|G:<doc>")`
over the sorted ids, label-blind within the class); L then sampled down to exactly **N_L = 130** (`random.Random(6083)`).
Allowances: allow_L(n) / allow_G(n) = the largest k with P(Binomial(n, fail line) <= k) <= 0.05 (allow_L(130) = 12;
allow_G(20) = 1, (30) = 3, (40) = 5). `score_heldout.verdict` runs UNCHANGED under the re-pin of P07's `install(0.15, 0.25)`:
GATE_L 0, GATE_G infinite, floors L = 130 / >= 6 documents / no document > 1/3; G >= 20 / >= 5 documents / <= 5 per document.

1. **Rater validity** fails -> INCONCLUSIVE. EACH of A and B gets >= **13 of the 15** controls right AND >= **3 of the 5** K2
   loops (review MINOR-4 (a)); A/B disagreement on the LOOP / GOOD / other partition <= **20 %** of the rated items.
2. **Side-wise**: B-L's own floor met and approvals > allow_L -> FAIL; B-G's own floor met and blocks > allow_G -> FAIL —
   even when the other side's floor is unmet (a PASS needs both).
3. Any floor unmet -> INCONCLUSIVE.
4. `score_heldout.verdict`'s steps 3-6 (C1 / C3 non-discriminating; the B-L(all) fallback; set validity) -> else **PASS**.

`floors_bypassed` is false on every result (score_v608 has no bypass). **INCONCLUSIVE-NONDISCRIMINATING is unreachable by
construction** (review NIT-4): every item is guard-passing and asked at 2,048, so C1 approves all 130 loops and C3 blocks
every good — both always fail their bars, steps 3 and 4 never fire. **H2 is empty**: a figure-only run asks every figure at
2,048. The four changes from v1.1's mechanics ((i) side-wise floors, (ii) the per-rater rate rule, (iii) the Door-1 strata
stop, (iv) N_L 130 with goods 40) are the plan's s0 (3); each is shown necessary by the plan's P02 / P02b.

## 5. The stop rule and the meter (plan s3)

* Run order: the 41 S128O pilot documents, then batch 1 (`CANDIDATES-v608.txt`) in a shuffle seeded **6080** (the leg's).
* **Door 1** (`eval/tools/oi608/v608_door1.py`), after each **40**-document chunk is run and rated by A + B, on A AND B
  CONSENSUS labels only (analyzer-blind; C / Fable not read): STOP starting documents when consensus loops (<= 4 per
  document) >= **145** AND consensus goods (<= 5 per document) >= **40** on >= **6** GOODS documents (documents holding a
  consensus good, review NIT-6); else at **200** cut documents (>= 1 first-call capture); else when batch 1 is exhausted;
  else at the meter. The relay names which stop fired and at how many cut documents (review NIT-2).
* **Meter of record** (lane V2, `eval/tools/oi608_v608.py`): ledger gateway attempts of every L-608V run root + every
  `check` line of the items-checked log `eval/reports/session-128/v608/runs/items-checked.jsonl` (schema
  `v608-items-checked-v1`; one line per item checked, written by `v608_items.py` BEFORE each dispatch, after the batch is
  ADMITTED: T + its checks <= 12,000, every item in its document's `usable_items`, no 5th check; `close` lines as labels
  become final) + the fixed calls; HARD STOP **12,000**. A short floor at the stop reads INCONCLUSIVE. The figpilot-style
  `runs/dispatch-log.tsv` is an additional record only.
* The C5 rehearsal batch (`v608_rehearsal.py`) is a THROWAWAY (review NIT-5): 15 controls rated once by each template,
  30 items checked, logged as `check` lines of purpose `rehearsal` (lane V2's FIXED `rehearsal_checks` 30) — never read by
  the scorer and never counted as the run's controls.

## 6. The doors (score_v608 refuses — exit 3 — unless all hold)

The PINS block equals the scorer's constants; the loaded analyzer triple equals `analyzer` / `thresholds_sha` /
`code_sha`; `git describe` shows the tag, this file is byte-equal to its tagged bytes and no `instrument_paths` entry differs
between the tag, HEAD and the working tree (an untracked file included); every run root is an L-608V root (not stopped,
void, a rehearsal or a `--limit` run) whose chain.json sha equals the key's; the key and the blind dir lie outside every run
root and the repository; every run root's RECORDED figure prompt sha (chain doors) equals `figure_prompt_sha256` (lane V2's
leg records it, it does not assert it — the blind builder and the scorer refuse a mismatch); every rated text's sha equals
the key's; PARITY per item (the analyzer re-run on the captured body
equals the verdict the capture recorded, the body sha re-computed, the rated text re-derived); the C and Fable lists equal
the lists the rule recomputes; every rater rated exactly its set in the closed vocabularies.

## 7. The relay (plan s6 C9; the r4 s5 package; review MINOR-2)

The verdict and the step that decided it; B-L approvals k of 130 with the Wilson 95 % interval against the pass line, the
fail line and the undecided band; B-G blocks of **n_G with its Wilson interval** against 25 % — a FAIL decided by the G side
alone at **n_G < 30 is labelled "low-power side"** (allow_G(20) = 1: a b = .02 checker wrongly FAILS ~.06 there; the
direction is wrong-FAIL only); the C1 / C3 / C0 / C2 readings; the adjudication trail (items to C, to Fable, labels changed
by direction); rater validity per rater, the v1.1 bars as a report-only row, Fable's calibration on the controls
(report-only); Door 1's consensus counts and the stop that fired; per-group counts; the dispatch-log totals; the plan's
imperfection ledger (s7) with each residual's direction. Directions first, numbers after the ONE Fable reading review.

## 8. What changed after the plan review (folds)

MINOR-2 (n_G + Wilson, "low-power side" at n_G < 30) -> s7; MINOR-4 (a) (per-rater K2 >= 3/5 beside 13/15) -> s4 (1);
MINOR-4 (b) (P02 at item error eps .05) -> `eval/reports/session-128/v3/probes/p02_decisive_eps.out`; NIT-3 (budget-2048
captures only) -> s2; NIT-4 (NONDISCRIMINATING unreachable) -> s4; NIT-5 (rehearsal is a throwaway, +26 fixed) -> s5;
NIT-6 (Door 1's ">= 6 documents" = goods documents) -> s5; NIT-7 (the strata stop's trade: P02 (2) without it reads the
known-better .988 correct / .011 wrong at 10,235 calls p50, with it .972 / .025 at 6,444 — about .016 of correctness for
~3,800 calls under the 12,000 limit; a fair trade, stated) -> here.

## 9. Pins

`thresholds_sha` / `code_sha` are written by `score_v608.py fill-triple` from the analyzer the checkout loads, AFTER V1
(ra@3) is merged and BEFORE the tag; the tool refuses unless the loaded analyzer is `oi608-ra@3`. A changed instrument
after the tag needs a NEW tag and a diff-scoped review.

<!-- PINS-BEGIN -->
```json
{
 "prereg": "prereg-oi608-figure-d-v2",
 "analyzer": "oi608-ra@3",
 "thresholds_sha": "8c421b46a5f7cbf2df4549d7a9e6a63597212d3b444046cf71048c035775fa49",
 "code_sha": "a92b92da52cb566768eb2d18bb97c9aac0ea3d20fd7fb1a161d88e5f902526ba",
 "pair": {"pass_line": 0.05, "fail_line_l": 0.15, "fail_line_g": 0.25, "alpha": 0.05},
 "n_l": 130,
 "floors": {"l_docs_min": 6, "g_min": 20, "g_docs_min": 5},
 "caps": {"l_per_doc": 4, "g_per_doc": 5, "rate_per_doc": 9},
 "first_budget": 2048,
 "gate_l": 0,
 "gate_g": "infinite",
 "h2": "none",
 "validity": {"k1_n": 10, "k2_n": 5, "controls_right_min": 13, "k2_right_min": 3, "disagreement_max": 0.2},
 "door1": {"loops": 145, "goods": 40, "goods_docs": 6, "chunk": 40, "cut_docs": 200, "meter_cap": 12000},
 "seeds": {"run_order": 6080, "k2": 6082, "l_sample": 6083, "doc_cap": 6084, "rate_cap": 6085},
 "batch_size": 15,
 "low_power_n_g": 30,
 "rubric_sha256": "7eefec36f8c68d17d5a31686fb5a2ecf89453249a1f2d9f989800de34c130bd6",
 "rater_template_sha256": "adf2e44021ad6bd73a97d7e27353ba92332848cc034b9ae2785a56db922fa5c3",
 "adjudicator_template_sha256": "b3d41b8634a49146705f6af919f914290f92a4be0905d6d203c7bf84bcb56edb",
 "k1_pack_sha256": "f60760f63840e71624b9df95fc58bd53a83a2217726ceb5ae47c749b15917eda",
 "k1_stored_sha256": "6ff01e1fd6511d446a9de6a16fc3d59b51309f289e510ec0f7f28a14ab5d0a66",
 "figure_prompt_path": "prompts/ocr/figure-v2.md",
 "figure_prompt_sha256": "6edaced494ea4f2aed73ace930418392ea28769b1533cc2ec8cfe37169eb037e",
 "candidates": {
  "eval/reports/session-128/o608pilot/CANDIDATES.txt": "34d73f440bc849178fbc85c02734ddf7e0ed73bdb7e06d5d439fdbbef0f6162d",
  "eval/reports/session-128/v608/CANDIDATES-v608.txt": "2358a36da71f0c6ad2bce48c03cd2e815f051dbbf867ebc661b4dee442fa6b2f"
 },
 "items_log": "eval/reports/session-128/v608/runs/items-checked.jsonl",
 "items_schema": "v608-items-checked-v1",
 "dispatch_log": "eval/reports/session-128/v608/runs/dispatch-log.tsv",
 "floors_bypassed_on_fresh_result": false,
 "instrument_paths": ["eval/tools/oi608", "eval/tools/oi433_arms.py", "eval/tools/oi608_pilot.py", "eval/tools/oi608_v608.py", "eval/packs/oi608", "src/km/ingest/figure_stage.py", "src/km/ingest/cut_capture.py", "src/km/ingest/response_analyzer.py", "prompts/ocr/figure-v2.md"]
}
```
<!-- PINS-END -->
