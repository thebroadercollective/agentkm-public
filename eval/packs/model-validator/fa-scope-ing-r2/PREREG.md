# P-OCR-FA on km-ocr, revision 2.2: route-like Persian pages, a required dots read first, the two-direction proof (OI-868)

**Id:** `FA-ING-OCR-KMOCR-r2.2`. **Status:** r2.1 PASSED its scoped Opus re-review (`REVIEW-OI868-r2.1.txt`, sha256
`39d83eb8eb12276bc012ec34def6002c617196ccfe91d27a0cb932b269b88343`: 0 BLOCKER / CRITICAL / MAJOR, 8 lesser; controller D-1705);
r2.2 is the ONE pre-landing edit that folds the lesser findings L1-L6 and L8 and the controller's ruling on L2 (REV.01: lesser
folds are not re-reviewed; `FOLD-LEDGER-OI868-r2.2.txt`); L7 (the review-binding lines) is re-stamped against the landed bytes.
No bar, clause, required cell or scorer function changed from r2.1: the rule and scorer ARE r2.1's (`tools/proof_r21.py`). r2.1 (`ffbd833b…f7db6c`) is kept. r2.1 folded the
Fable 5.2 FULL review of r2 (`REVIEW-OI868-r2.txt`, sha256 `c002c8e4786d258702fc474a80a3fa5f8f25233b9c028fa31a6179e1ba95aaf0`:
FAIL on 5 MAJORs, 13 lesser) under the controller's D-1698, which accepts the reviewer's rulings. Session 147, pre-reset item
under owner rule R-147-8; author Opus 5.5, 2026-12-10; written at zero model cost (no endpoint called, no database row
written). The fold, finding by finding: `FOLD-LEDGER-OI868-r2.1.txt`. r2 (`PREREG-OCR-FA-KMOCR-r2.md`, sha256 `4de46775…ed64a`)
and the frozen PREREG are kept untouched. Nothing below moves after a km-ocr PERSIAN number on these pages exists (section 13).

**What it revises, and what it leaves alone.** As r2: ONE sub-leg of the frozen FA-B2 ingestion PREREG
(`eval/packs/model-validator/fa-scope-ing/PREREG.md`, sha256 `6ce742f7…298496`, frozen at `c74425933`), P-OCR-FA on `km-ocr`
(its section 4 km-ocr half, its section 0 PLANE.15 row as applied to it, its section 8 twin rule as applied to it). The frozen
readings stand (P-OCR-FA on `km-ocr-dots` SERVED-ADEQUATELY twice at ING-2; P-EMBED-FA, P-VISUAL-FA, P-EXTRACT-FA, P-FIGURE-FA as
recorded). Every frozen section 0 row not replaced in section 2 binds. Evidence about the served alias, never about the corpus;
it lights no gate row and moves no lever (EVAL.10).

**Planned landing (the builder's, after the re-review).** This file and the pack (`pack/`: `authored_r2.py`, `compose_r2.py`,
`pages-r2.jsonl`, the 48 HTML sources, the render runline, `render-image-sha256.txt`) under
`eval/packs/model-validator/fa-scope-ing-r2/`; the zero-cost evidence under `eval/reports/session-147/oi868-r2/` (`proof/`
the r2 outputs, `proof21/` the r2.1 outputs and `proof21/cells/`, `proof22/` the r2.2 cost, `census/` with the reviewer's cross-tabs as
`census/census-x-review.out`, `pack/compose-r2.out`); the TEST CARD cites those paths. The census input list (document sha256s)
stays under `local-only/` (LANE.09).

## 1. Why a revision

1. **The frozen precondition consumed the question** (W1-4 FINDINGS section B): its one unit, `ocr:fa:01`, a medium-tier
   Persian page, read CER 0.4302 (2026-11-18) and 0.4358 (2026-12-10) against a 0.15 bar, so the km-ocr leg never ran. Both
   reads are LETTER-REVERSED (production's `letter_order_reading`: route True, reason `reversed`;
   `proof21/real-outputs-r21.out`): a page failure the verdict should count.
2. **The leg matters, and production already shows what km-ocr loses** (counts only; `census/kmocr-failure-modes.out`,
   `census/census-x-review.out`). On today's store 122 of 265 Farsi OCR pages (46.0 %) keep km-ocr's text, 120 by
   `picture_reroute`; 98 carry real text. Over the 161 Picture-flagged Farsi pages production's own rules took km-ocr's read
   away on 41 (23 letter-reversed, 18 runaway) and one more was near-blank where dots read text: 42 of 161 = 0.261, a lower
   bound. On pages shaped like this pack (no table, at most 5 pictures, picture area under 10 % or 30-60 %) it is 24 of 89 =
   0.270; with a table 15 of 30 (0.500), without 26 of 102 (0.255); by length (dots characters) < 300: 3 of 24, 300-1,100: 6
   of 22, 1,100-1,500: 13 of 51, >= 1,500: 19 of 35; 20 of the 42 sit in 3 of the 28 documents. A further 17 of the 91 kept
   pages carry reversed-order evidence production does not act on (15 report-only, 2 uncorroborated): they stay in canon;
   they are evidence, NOT shown to be failures, and do not raise the 0.261. The owner ruled R-143-60 on exactly these two
   modes (loops and letter reversal on Persian reroutes); 41 of the 42 are that rule at work.
3. **The frozen pages are not the route's pages** (engine-independent census, `census/route-shape-census-all.out`): median
   1,309 dots characters, 17 lines, 0 headings, 1-5 pictures (median 2) at a median 4.2 % of the page, 30 of 132 with a table.
4. **R-147-13** (owner, standing): no test is run unless it is first shown, on the exemplars it will use and at the smallest
   effect that matters, to detect both a gain and a loss, with stated power. Section 8.

## 2. Standing rules: inherited, and the rows this revision replaces

Inherited from frozen section 0 for both aliases this leg calls (`km-ocr`, `km-ocr-dots`): gateway stable names only
(PLANE.05; `km-ocr-dots` reached exactly as production reaches it, `ocr_page(model=[ocr].hybrid_dots_model)`, refused if that
key does not name `km-ocr-dots`); dispatcher admission (PLANE.06); `--adapter live` (EVAL.25); cache bust (EVAL.18); thinking
stated (PLANE.16) with the frozen deviation (`ocr_page` takes no extra body; D7: a think block VOIDS the run); fan-out at the
per-engine cap (PLANE.13; cap 8 for each alias, `[dispatch.engines]` at 321e594a2); engine identity at both ends of each run,
every field printed (PLANE.07, PLANE.24); checkpointing and `--resume`; no silent overwrite; client purpose `eval`.
**Replaced:** the PLANE.15 row (section 3), the call ceilings (48 per run per alias, section 14), the twin rule (section 7),
the pack (section 5); identity across A and B is added (section 4).

## 3. Preconditions (replace the frozen PLANE.15 row for this leg)

No precondition carries a CER bar and none touches a Persian unit.

- **P0-dots.** `python scripts/ops/probe_endpoints.py --name km-ocr-dots` (its own `ocr_dots` row): SERVED-OK, "non-empty
  content", rc 0, committed. Its checkable answer is weaker than km-ocr's integers; the scored dots read of section 9 step 2 is
  the stronger health check of that alias.
- **P0-kmocr.** `python scripts/ops/probe_endpoints.py --name km-ocr`: SERVED-OK, "the page's integers read back", rc 0,
  committed (PLANE.15 through PLANE.26; a synthetic integer page, any script).
- **R0-dots, dots mechanics rehearsal (BG.15; L5).** `--run rehearsal --limit 1` of the dots leg (one call, the leg's first
  unit in its order, the English twin of `rp01`): it passes iff one answer is recorded with `finish_reason` `stop`, no think
  block, production's dots path returns a layout (readable or not, recorded), the r2.1 scorer returns a record, and the
  identity at its start and end compare equal. No bar; a separate run, never part of the dots pair. Fails: an instrument
  fault, repaired in the runner and R0-dots re-run, before dots run A.
- **R0, km-ocr mechanics rehearsal (BG.15).** `--run rehearsal --limit 1` of the km-ocr leg; the unit order is EN first, so
  its one unit is the English twin of `rp01` (light tier). That unit IS a scored EN unit of the leg; R0's read is a separate
  run, never part of runs A / B or the verdict, and carries no bar: it passes iff one answer is recorded with `finish_reason`
  `stop`, no think block, the r2.1 scorer returns a record, and the identity at its start and end compare equal. Its CER is
  recorded report-only.
- **Dispositions (m9).** P0-dots fails: no km-ocr Persian call (the dots read is required first); the controller is told the
  alias is not served (PLANE.18: the normal dev state, never a FAIL); not a reading. P0-kmocr fails while P0-dots passes: the
  dots read may run (it repairs nothing on km-ocr and spends 97 cheap calls), the km-ocr leg waits for the next serve. R0 or
  R0-dots fails: an instrument fault, repaired in the runner and the rehearsal re-run.

## 4. The serve read at the point of use (PLANE.01, PLANE.07) and identity across A and B

Before the preconditions: read the arrangement (the owner's stated serve, or `probe_endpoints.py` with
`km.common.serving.engine_serve_identity`) for BOTH aliases and record root, engine, build, `max_model_len`, cache dtype,
block size and prefix caching. The 2026-12-10 read for km-ocr: root `Qwen/Qwen3-VL-8B-Instruct`, `gpu-host.local:8005`,
`max_model_len` 32768, cache fp8, block 64, prefix caching True, vLLM `0.35.0rc1.dev597+g2ef14f90f.d20261209`. A build is
recorded, never required. A different root is read as a reading of that root, stated in the header. **Within a run** a
compared field that moves voids the run (frozen). **Across A and B (m4):** the pooled verdict needs every compared field of the
alias equal from A's start to B's end; if a field moved between them, B is re-read on A's serve, or both runs are re-read on
the new serve after its own preconditions; a pair is never pooled across a re-serve (the pooled verdict refuses it).

## 5. Population: 24 authored route-like Persian pages and their 24 English twins (unchanged from r2)

Authored pages with exact references, shaped to the route (r2 section 5, kept verbatim in substance): 8 letters, 9 reports, 3
figure pages, 4 notices; text-free SVG pictures, 1 / 2 / 3 / 4 / 5 per page on 8 / 5 / 5 / 2 / 4 pages; one reading order;
19 light and 5 medium scans (rp05, rp10, rp14, rp19, rp22) by `render_scan_sim.py --tier`, seed 20261210, twins sharing
basename, tier and dpi; faces Noto Naskh Arabic, Noto Sans Arabic, DejaVu Sans (8 each). Fa reference lengths: MEDIAN 960
characters (mean 969; r2 said "median 969", m10), 4 / 2 / 8 / 6 / 4 pages by bucket <300 / 300-700 / 700-1,100 / 1,100-1,500 /
>= 1,500. Pins: `pages-r2.jsonl` sha256 `d26dea5229bac66b05a038d4ac2e80c389ee1fdbbf7746bfbd07e8637a2637ef`; sources joint
sha256 `8e05fbe490527f666a30c1ab83a058b5f6570d64f95d87e1466d2cb621660aa6`; the 48 images in `render-image-sha256.txt`
(sha256 `9fd315735c1ce2e5ddb580a83576f3e2743793340ad1012e45a198127f8e064a`); the runner refuses a differing image. What the
pack can stand for and what it cannot: section 15.

## 6. Measurement

- **The km-ocr call:** production's, as frozen section 4: `LLMClient.ocr_page(image, prompt=[ocr].prompt_path, model="km-ocr",
  max_tokens=4096, temperature=0.1, repetition_detection, read_timeout_s)`; no escalation, no cut-retry (frozen zh m-6). The
  prompt file `prompts/ocr/v2.md` has sha256 `d4dd7516…`; the RENDERED prompt the request carries has sha256 `de20440a…`
  (2026-12-10; m10); both are stamped.
- **The dots call:** production's dots path, as frozen section 4: `ocr_page(model=[ocr].hybrid_dots_model, prompt=
  DOTS_LAYOUT_PROMPT, ...)`, then production's fence strip, `json.loads(strict=False)` and `dots_json_to_markdown`. A page's
  **Picture flag** = dots returned at least one element of category `Picture` on it. An unreadable layout scores the page as
  fully missed (bad, class `layout`; frozen rule).
- **What production keeps of a km-ocr answer:** `normalize_ocr_markdown`, then `apply_no_text_sentinel` (whole-page
  `[NO_TEXT]` = abstained, nothing kept; an inline sentinel line stripped), then the near-blank floor (`alnum_count` < 10:
  nothing kept). The dots markdown passes `normalize_ocr_markdown` (the caller's step, frozen).
- **The r2.1 scoring fold, both sides:** the frozen `fold_for_score` (production's FTS split fold + the F5 canonicalization),
  after: the colon (r2), the comma, semicolon and question mark, Persian and ASCII (F2 (ii)), `<br>` and markdown backslash
  escapes (m8), each to a space or removed. **What is hidden of the ZWNJ choice (F2 (i); worded exactly, L3): a ZWNJ the
  REFERENCE carries is hidden whichever way the engine writes it:** as a space (the fold already maps ZWNJ to a space) or
  JOINED (the folded reference is built piecewise at its ZWNJ, identical to the whole fold on 24 of 24
  pages, 374 positions; an alignment edit that only deletes the space standing for a reference ZWNJ is not counted, and its
  count is reported per read, `zwnj_join`). NOT hidden: a ZWNJ or a space the engine INSERTS where the reference joins (it
  scores as an edit; COUNTED, section 7.2). The decimal separator U+066B against `.` stays COUNTED (production's search fold keeps U+066B; max 0.0093 on
  a page). Picture labels are COUNTED (class `picture_label`, section 9).
- **CER** = counted edits of `Levenshtein.opcodes(folded reference, folded kept text)` / folded reference length; the runner
  asserts the opcode distance equals `Levenshtein.distance` on every read and pins rapidfuzz `3.14.5` (with the ZWNJ mask the
  CER and the omission run depend on the alignment returned; the version is printed in every output).
- **The omission statistic (F1, the reviewer's definition):** walk the opcodes in order with run = 0; a `delete` that is not
  only masked ZWNJ spaces adds its reference length to run (best = max(best, run)); an `equal` longer than 2 characters resets
  run to 0; `replace` and `insert` neither add nor reset. **A read is BAD, class `omission`, when best >= 40 folded reference
  characters** (about one line, 7-8 Persian words); the class is named `displacement` instead when the deleted run re-appears
  in the answer (`fuzz.partial_ratio` >= 90); both are bad.
- **A read is BAD** iff abstained, near-blank, cut at the cap (`finish_reason` `length`) or stopped by repetition detection
  (class `runaway`), CER > 0.15 (class `cer`), omission / displacement, or (dots) an unreadable layout. Every bad read names
  one class, in that order.
- **Per-read record:** CER, edits, folded reference length, bad class, sentinel class, near-blank, finish and stop reasons,
  `zwnj_join`, the longest bridged deletion run, omission or displacement, picture-label lines counted, completion tokens,
  orthography counts and token recall (report-only), and production's `letter_order_reading` of the raw answer with BOTH its
  route flag and its reason (m11: a partly reversed page is recorded and never swapped; "reversed" in the proof's mode mix is
  not "swapped" in the canon view).

## 7. The verdict rule (r2.1), read on the pooled pair A + B, for each alias

### 7.1 Clauses

A and B are each 24 fa + 24 en reads of the same images; the pair is 48 + 48 reads.

| Clause | Bar | Basis |
|---|---|---|
| complete | 24 + 24 reads in each run | frozen |
| identity | compared fields equal from A's start to B's end | r2.1 (m4) |
| en_control_valid | median EN CER <= 0.0173, and bad EN reads <= 4 of 48 | frozen; r2.1 (m2); else CONTROL-INVALID |
| fa_pooled_cer | pooled capped fa CER <= 0.0519 | frozen bar; r2 statistic |
| fa_vs_en_twins | pooled capped fa CER - pooled capped en CER <= **0.028** | r2.1 bar (F3, ruling (a)) |
| fa_bad_pages | bad fa reads <= 4 of 48, a fa read counting only when the EN twin read of the same page in the same run is not bad | r2 allowance; r2.1 attribution (m2) |
| fa_medium_vs_en | median fa CER - median en CER over the medium-tier reads <= 0.10 | frozen sanity clause (D-164) |

SERVED-ADEQUATELY iff every clause holds; NOT-ADEQUATE otherwise; CONTROL-INVALID, INCOMPLETE and VOID are the no-reading
verdicts. Pooled capped CER = sum over ALL reads of min(edits, 0.15 x reference length) / sum of reference lengths. The
English twin is the instrument's control (same page, same scan, same engine), never the target the Persian is judged against
(section 11 (4)).

### 7.2 What scores as irrelevant (C1, `proof21/c1-irrelevance-r21.out`)

A perfect transcript of every one of the 48 pages scores CER 0 under every legitimate variant r2 registered (heading markers,
picture placeholder markup, an inline `[NO_TEXT]` line, wraps, Arabic yeh / kaf, ASCII digits, ZWNJ as a space, bidi marks, a
header block as a GFM table, all at once) AND under every variant of the reviewer's C1 extension: every ZWNJ dropped (24 of
24 fa pages CER 0), ZWNJ as ZWJ or narrow space, Arabic-Indic digits, tatweel, Persian punctuation written in ASCII and the
reverse, NBSP, thin space, tab, zero-width space, BOM, CRLF, doubled spaces, bold, bullets, block quotes, rules, code fences,
`<br>` wraps, markdown escapes, RTL embeddings, isolates and marks, bracketed and markdown image labels. The longest bridged
deletion run on any perfect transcript is 0.

**COUNTED, registered (scored as edits on the search-sees principle; no scorer change; per-page maximum CER of a perfect
transcript carrying the encoding at every position):**

| Encoding a writer may use | Pack positions | Max page CER | Real routed Farsi pages (km-ocr / dots text) |
|---|---|---|---|
| decimal separator U+066B written `.` | 32 on 13 pages | 0.0093 | U+066B written 0 / 0 |
| picture labels: plain word, parenthesised, HTML comment, `<img>` | per picture | 0.2315 / 0.2778 / 0.3472 / 0.6713 (short pages; 3-6 bad reads) | not counted |
| ezafe on heh (reference U+0647 U+0654) written U+06C0 | 36 on 14 pages | 0.0132 | U+06C0 2 / 1 |
| ezafe on heh written heh + ZWNJ + yeh, or heh + space + yeh | 36 on 14 pages | 0.0264 | heh + ZWNJ + yeh at word end 19 / 7 |
| a ZWNJ or a space INSERTED before an attached plural suffix where the reference joins | about 36 on 16 pages | 0.0108 (median 0.0012) | not counted |
| U+066C (Arabic thousands separator) written `,` or dropped | 5 on 4 pages | 0.0013 | 0 / 0 |
| less plausible for Persian: `.` as U+06D4; `-` as an en dash; `/` as U+2215 | | 0.0172 / 0.0064 / 0.0105 | not counted |

(Bare heh for the ezafe scores 0: the fold drops U+0654.) Power with them: known-better plus the registered habits plus ONE of
U+06C0 / heh + ZWNJ + yeh / an inserted ZWNJ at every position reads SERVED-ADEQUATELY 0.9643 / 0.9661 / 0.9644 (lower bounds
0.9607 / 0.9626 / 0.9608, 8,000 shared pairs each): none costs a required cell SINGLY. All three stacked with U+066C, each
at every position, read 0.9570 (0.9531) at 8,000 pairs, and its first 4,000 pairs 0.9547 (0.9490): the stacked worst case
sits close to the bound (REVIEW-OI868-r2.1 L3; figures there). The dots read tabulates its Persian edits by these classes
and the registered ones (section 9 step 2), and decimal-separator edits are reported per read: neither engine writes U+066B on
the 161 routed Farsi pages, so the pack's 32 positions will almost surely be edits for both aliases (about 0.0014 of the
Persian CER; inside the margin, a writing-convention share named under R-143-38 (2)).

### 7.3 What changed, and why

From the frozen km-ocr rule (r2, kept): **R1** pages 10 -> 24 with a bad-page allowance of 2 per run (pooled 4 of 48);
**R2** the twin pools and no longer vetoes; **R3** the character clauses read the pooled capped CER; **R5** the zero-bad-finish
clause folded into the bad-page count (a runaway is a page failure); **R6** the colon rule. From r2 (the review): **F1** the
omission clause; **F2** the ZWNJ choice of a REFERENCE ZWNJ hidden both ways (spaced or joined; an inserted ZWNJ stays counted) and Persian
punctuation folded; **F3** the deficit bar 0.035 -> 0.028
(r2's own pre-named rule, "the largest candidate at which every required cell clears 0.95", selects 0.028 once the sigma 1.0
cells are required: 0.030 fails it); **m2** r2's `fa bad <= en bad + 4` could never bind (fa bad <= 4 was already required)
and is replaced by the twin attribution and the EN bad-read limit; **m8** `<br>` and escapes folded; **m4** identity across A
and B.

## 8. The two-direction proof (R-147-13), at zero model cost

### 8.1 The smallest effects that matter, and what stays unread

- **Pages, 25 %.** It is the smallest page-failure rate n = 24, k = 2 reads at 0.95 (exact binomial 0.960): the size is set by
  the page count. Its anchor is the real route: 0.261 on all Picture-flagged Farsi pages, 0.270 on the pack-shaped subset
  (re-weighted to the pack's lengths about 0.29); a clustered rate (3 documents carry half), and clean authored scans may fail
  less. Failure modes in the census mix (letter-reversed 23, runaway by repetition 11, cut at the cap 7, near-blank 1).
- **Characters.** Known-better 0.010 errors per letter (one Persian word in 20); known-worse 0.060 (one word in four); CER is
  about 0.8 x the per-letter rate; each page's rate log-normal, sigma 0.7, with the sigma 1.0 cells REQUIRED (F3).
- **Omission.** Half of one paragraph silently gone on 25 % of the Persian pages (a random paragraph, its middle, or the
  first paragraph), everything else known-better.
- **Unread (stated in the reading and in section 15):** page-failure rates 0.10-0.20 (exact, shared model: NOT-ADEQUATE 0.436 /
  0.720 / 0.886 at 0.10 / 0.15 / 0.20); character rates ABOVE 0.010 AND BELOW 0.050 per letter at the 0.028 bar (0.020 itself
  reads SERVED-ADEQUATELY 0.93; 0.050 reads NOT-ADEQUATE 0.96; section 8.3); drops under 40 characters (a quarter of a
  paragraph on 25 % of pages reads NOT-ADEQUATE 0.929, close to read; a tenth 0.0095); omission on fewer than a quarter of the
  pages (20 %: 0.885, 15 %: 0.728). The informative figure in that zone is the count: the reading gives the
  bad-page count with its exact one-sided 95 % upper bound (0 of 24: 0.117; 1: 0.183; 2: 0.240; 3: 0.292).

### 8.2 Exemplars, supply, noise floor (PG-1 .. PG-3)

The references are the authored text, independent of every engine (PG-1). Planted outputs are SYNTHESIZED from the pinned
references (R-139-13): perfect transcripts with every legitimate variant, then character errors, page-failure modes, omission
shapes or orthography habits; never a degraded image. Supply: 24 pages per language against the n >= 23 the page MEM needs
(`proof/nk-table.out`). Noise floor, real reads that exist (`proof/noise-floor.out`): dots A / B on the frozen plain pages,
identical CER on 19 of 20, bad class equal on 20 of 20; km-ocr `ocr:fa:01` on two builds, bad both. The required dots pair of
section 9 adds the real twin floor on THESE pages before any km-ocr Persian read. Section 8 is the SIZING stage (assumed
inputs); the PROOF stage on real exemplars is section 8.5.

### 8.3 Results: the whole r2.1 rule (`proof21/cells/`, `proof21/cells/proof-table-r21.out`)

The scorer and rule are `tools/proof_r21.py`; its page scorer is the reviewer's r2.1 patch ported verbatim (port check: 2,880
synthesized reads, 0 differing fields, `proof21/portcheck-r21.out`). P = share of synthesized pairs with the wanted verdict;
lo95 = one-sided 95 % Wilson lower bound; seeds per chunk of 250 pairs, sha256(`oi868-r21|<cell>|<model>|<chunk>`).

| Required cell (fa per-letter rate; page failures) | Wanted | Shared: P (lo95), 8,000 pairs | Independent: P (lo95), 4,000 pairs |
|---|---|---|---|
| known-better (0.010; 3 %) | SERVED-ADEQUATELY | 0.9669 (0.9634) | 0.9830 (0.9793) |
| known-better, sigma 1.0 | SERVED-ADEQUATELY | 0.9610 (0.9573) | 0.9868 (0.9834) |
| known-better + every ZWNJ joined | SERVED-ADEQUATELY | 0.9657 (0.9622) | 0.9880 (0.9848) |
| known-better + all orthography (joined ZWNJ, ASCII comma / semicolon / decimal) | SERVED-ADEQUATELY | 0.9663 (0.9628) | 0.9860 (0.9826) |
| known-worse pages 25 % | NOT-ADEQUATE | 0.9574 (0.9535) | 0.9978 (0.9961) |
| known-worse characters 0.060 | NOT-ADEQUATE | 0.9955 (0.9941) | 0.9992 (0.9981) |
| known-worse characters 0.060, sigma 1.0 | NOT-ADEQUATE | 0.9607 (0.9570) | 0.9928 (0.9902) |
| omission: half a random paragraph on 25 % | NOT-ADEQUATE | 0.9605 (0.9568) | 0.9972 (0.9955) |
| omission: the middle of a paragraph | NOT-ADEQUATE | 0.9580 (0.9542) | 0.9970 (0.9952) |
| omission: the first paragraph | NOT-ADEQUATE | 0.9554 (0.9514) | 0.9965 (0.9946) |

All 20 required cells clear 0.95 on their lower bound; the lowest is 0.9514 (omission, first paragraph, shared). Realised
plant sizes (pooled capped deficit, mean): known-better 0.0078-0.0093, pages 0.0388, characters 0.0491 (sigma 1.0: 0.0444),
omission 0.0300-0.0311. The twin attribution (m2) costs nothing measurable: known-worse pages shared 0.9574 (0.9535) with it,
0.9580 (0.9542) without (`cell-worse_pages-shared-notwinexcl.out`). These reproduce the reviewer's r2.1 block within draw
error (known-better 0.9670 / 0.9636 there). The re-review reproduced all 20 cells byte-identically from the tool and replicated
the 10 shared cells under independent seeds (lowest lower bound 0.9539; pooled with these, 16,000 pairs each, lowest 0.9551).
The page and omission cells sit on the page clause's exact binomial ceiling (P(>= 3 of 24 pages fail | 0.25) = 0.9602): their
lower bounds are thin by construction, not by a weak instrument.

**Report-only edges** (`proof21/cells/proof-table-r21.out`, sha256 `169ca915399055265e29b873aeafc4e3fa08244b48c5c84019a54c110b396a4c`;
shared, 2,000 pairs each; P(SERVED-ADEQUATELY)):

| Edge | P(SERVED-ADEQUATELY) |
|---|---|
| failed pages 10 % / 15 % / 20 % | 0.5755 / 0.2800 / 0.1265 |
| 0.020 / 0.030 / 0.040 / 0.050 errors per letter | 0.9315 / 0.6765 / 0.2155 / 0.0385 |
| half a paragraph dropped on 20 % / 15 % of pages | 0.1150 / 0.2720 |
| a quarter of a paragraph dropped on 25 % of pages | 0.0710 |
| a tenth of a paragraph dropped on 25 % of pages | 0.9905 |

**Omission false alarms** (the cells' counts on mode-free reads): 1 of 2,234,803 known-better Persian reads (in
known_better_s10, a heavy-tail rate draw) and 0 of 6,748,102 English reads; on real reads 0 of 40 dots reads (longest run 1)
and km-ocr's reversed page a longest run of 5 / 6; perfect transcripts 0.

### 8.4 Power statement

On these exact 24 + 24 pinned pages, with the real scorer and production's post-processing, the r2.1 rule reads SERVED-ADEQUATELY for a known-better engine (0.010 errors per letter, 3 % failed pages) at a lower bound of at least 0.9573 in every required variant (sigma 1.0, every ZWNJ joined, all orthography habits), and NOT-ADEQUATE for 25 % failed pages (0.9535), 0.060 errors per letter (0.9941; 0.9570 under sigma 1.0) and half a paragraph silently dropped on 25 % of pages (0.9514 to 0.9568), worse twin model quoted, 8,000 shared and 4,000 independent pairs per cell. Not decisively read, stated in the reading: 10-20 % failed pages, 0.020-0.045 errors per letter, drops under 40 characters, omission on fewer than a quarter of the pages.

### 8.5 The proof on real exemplars (after the dots read, before any km-ocr Persian call; zero model cost)

Required (D-1701; the review's SENS.03 / SENS.05 stage, not yet ruled as a rule): the known-better arm and the three plants are
re-synthesized FROM dots' REAL reads of these 48 pages (R-139-13: the real read is the base text; errors and modes are applied
to it) and run through the r2.1 rule. PINNED (L1), so a sound instrument passes and nothing is chosen after a miss:

| Cell | Arm on the real base | Shared pairs | Independent pairs |
|---|---|---|---|
| real_known_better | fa 0.010 errors per letter added, 3 % failed pages (census mode mix); en 0.005, 1 % | 16,000 | 4,000 |
| real_worse_pages | as known-better with 25 % failed Persian pages | 16,000 | 4,000 |
| real_worse_chars | fa 0.060 errors per letter added, 3 % failed pages | 16,000 | 4,000 |
| real_omission | 25 % of Persian pages lose half of one random paragraph (`bd:0.5:rand`) | 16,000 | 4,000 |

Every cell: sigma 0.7 for the page-rate draw, medium tier doubled, the twin models `shared` and `independent` as in 8.3; seeds
sha256(`oi868-r22-real|<cell>|<model>|<chunk>`)[:12] over chunks of 250 pairs, in chunk order; one-sided 95 % Wilson lower bound;
each of the 8 cells must clear 0.95 on its lower bound. If the real-base cells equal the sizing cells of 8.3, all four shared
cells clear together with probability about 0.998 at 16,000 pairs each (REVIEW-OI868-r2.1 section 7: 0.30 at 2,000, 0.93
at 8,000); every shared cell carries 16,000 pairs, as the controller pinned (D-1705).
- **The base:** for each page and language, dots' kept text from run A (production's dots path, then `normalize_ocr_markdown`).
  The real base carries its own formatting: the legitimate-variant renderer is not applied on top. Errors are applied as in
  8.3 (`char_noise`, the page-failure modes); the omission shape deletes, from the base, the span `rapidfuzz.fuzz.
  partial_ratio_alignment` aligns to the first half of the chosen reference paragraph.
- **A page dots read BAD** (in run A or run B, by the r2.1 scorer) **takes the perfect transcript of its reference as its
  base** instead, counted and reported. A real dots failure therefore never eats the known-better arm's page allowance, and it
  cannot falsely stop a sound instrument; with dots SERVED-ADEQUATELY at step 2 there are at most 4 such reads of 48.
- **A miss is never re-run with more draws.** A cell under 0.95 on its lower bound is an instrument finding before the Persian
  spend (section 8.6).
- **Built by the runner lane** with unit tests that pin these counts, the seed prefix and the bad-base rule (section 14).

### 8.6 The fail rule

A required cell under 0.95 on its lower bound, found now, by the re-review or at 8.5, REPAIRS THE INSTRUMENT before any km-ocr
Persian call (more pages, another statistic, a bar from a pre-named set, or a larger MEM put to the owner as his choice, with
its cost); if no repair passes at an acceptable cost, the owner is told "this cannot be tested at this cost" with the options,
as its own decision (EVAL.32). No NO READING is planned: every no-reading outcome of section 9 has a registered cause and
repair.

## 9. Run order and the disposition of every outcome (EVAL.33)

1. **Serve read** of both aliases (section 4); **P0-dots**, **P0-kmocr**, **R0-dots**, **R0** (section 3).
2. **The dots read, REQUIRED, before any km-ocr Persian call (F4, ruling (e)).** `km-ocr-dots` reads all 48 pages, run A then
   run B (96 calls), scored by the r2.1 scorer against the references and judged by the WHOLE r2.1 rule on its pooled pair (a
   pass on per-run figures is not a reading of it; EVAL.05, EVAL.26). It supplies: the real known-good of C3; the Picture flag
   per page; Persian-only scoring classes seen on real output while a repair is still allowed; the real twin noise floor on
   these pages; the dots half of the canon replay. Its Persian edits are TABULATED by the counted classes of 7.2 (decimal
   separator, picture labels, ezafe forms, an inserted ZWNJ, U+066C) and the registered folds, so a scorer repair can still be
   decided before any km-ocr Persian number (L3).
   - **Picture floor:** a Persian page counts as flagged when dots reports a Picture element on it in BOTH runs. Floor: at
     least 20 of the 24 Persian pages flagged.
   - **Dispositions:** dots SERVED-ADEQUATELY with the floor met -> step 3. Dots unserved -> no km-ocr Persian call; not a
     reading. Dots NOT-ADEQUATE or CONTROL-INVALID -> instrument suspect first (EVAL.17): the cause is read per page and class;
     a scorer cause is repaired as a perfect-transcript irrelevance only (CER 0 on the whole C1 set, no C3 verdict changes) and
     reviewed; a pack cause (a face, the medium tier, a block whose visual order differs from its reference order) is repaired
     by re-composing / re-rendering / re-pinning and re-reading dots, reviewed; both are allowed because no km-ocr Persian
     number exists yet. A real dots misread of these pages means no real known-good exists: the controller decides, as its
     own decision. **Floor not met -> the run STOPS before any km-ocr Persian call and goes to the OWNER as a finding: the
     pack does not represent the route** (controller ruling on L2, D-1705). km-ocr reads only pages dots flags Picture
     (`picture_reroute`), so NO re-scoped verdict may close OI-868 on pages production never routes to km-ocr; what follows
     (a pack repair: re-authored pictures, re-rendered, re-pinned, dots re-read, reviewed) is decided with the owner.
3. **The proof on real exemplars** (section 8.5); a required cell under 0.95 -> section 8.6, before any km-ocr Persian call.
4. **km-ocr run A:** its 24 EN reads, then the **control gate**: median EN CER <= 0.0173 and bad EN reads <= 2 of 24. The gate
   is a SPEND GUARD on run A's English half; the pooled clause of 7.1 decides (m5). Held: run A's 24 Persian reads follow.
   Not held: run A stops before any Persian call; the cause is read on the 24 English answers (below). Then **run B**, the same
   order and images.
5. **The km-ocr pooled verdict**, then the **canon replay**: for each Persian page and run, `picture_reroute_selection` (the one
   production function) on the page's km-ocr read and dots read, with `[ocr].hybrid_picture_dots_select` and
   `hybrid_picture_dots_select_arabic` as km.toml sets them at the read (EVAL.28: an instrument never inherits a lever it
   measures; these are read, recorded and replayed, not measured), giving the text production would keep. Then the reading of
   section 10.

| Outcome | Disposition |
|---|---|
| an answer with text | scored (section 6) |
| an empty answer | nothing kept: CER 1.0, bad (class `cer`) |
| a whole-page `[NO_TEXT]` / a near-blank answer | bad (abstained / near-blank) |
| an inline `[NO_TEXT]` line | stripped as production strips it; the rest scored |
| `length` finish / repetition stop | bad (runaway) |
| a bridged deletion run >= 40 | bad (omission, or displacement when the run re-appears) |
| an unreadable dots layout | bad (layout) |
| picture-label lines (plain word, parenthesised, HTML comment, `<img>`) | COUNTED (class picture_label), reported per read; a language-neutral habit is attributed by the twin rule of 7.1 |
| CONTROL-INVALID seen on the EN answers or the dots answers, from picture labels | a registered repair: a label fold restricted to the registered forms adjacent to a picture position, a perfect-transcript irrelevance only (CER 0 on the C1 set, no C3 verdict changes), reviewed; EN re-scored at zero cost; run A resumes with its Persian half |
| CONTROL-INVALID from another scoring class C1 missed | the same repair path, for that class |
| CONTROL-INVALID from the engine misreading English | an engine finding to the controller; the leg is re-read on the next serve with its own preconditions |
| a think block | the run is VOID (frozen D7) |
| an identity field moving within a run | the run is VOID |
| identity fields differing between A and B | not pooled: B re-read on A's serve, or both re-read (section 4) |
| a unit error (transport, refusal past the ceiling) | an error row; `--resume` re-reads only missing / errored units |
| INCOMPLETE after `--resume` | a runner fault: repaired, the missing units re-read under the same run id |

## 10. The reading, in its fixed order (ruling (c); neither part is relayed without the other)

1. **PRODUCT (what reaches canon under today's setup).** On the Persian pages dots flags as Picture, from the canon replay:
   pages whose kept text is bad, carries an omission, and its pooled capped CER; how many km-ocr bad reads production would
   hand to dots (route and reason), and how many it would keep. Then the real-page census of section 1 item 2. Both labelled
   **counts that read neither gain nor loss** (no proof stands behind them), with the limit that the escalate-once retry is
   not replayed.
2. **ENGINE ALONE (the verdict of record).** The registered verdict of km-ocr on the pooled pair; Persian figures in absolute
   terms first: bad reads by class (with the displacement-flagged reads INSIDE class `cer` counted separately, from
   `omission_kind`, so a page whose text is complete but reordered is not read as lost text; L8) and the bad-page count with
   its exact one-sided 95 % upper bound, the pooled capped CER;
   the English twin as the instrument's control line, never as the target Persian is judged against; the detectable sizes each
   way (25 % pages, 0.060 per letter, half a paragraph on 25 %, at 0.95) and the unread zones of 8.1.
3. **LIMITS**, three lines: no table pages (30 of 132 route pages; failure 0.500 there), clean scans, 24 pages.

The verdict of record stays on the alias alone: OI-868's close criterion is "each alias has a verdict under the PREREG"; the
canon view depends on a second engine and two production levers, carries no proof and cannot be a verdict. Reported besides,
never part of the verdict: A-alone and B-alone verdicts; per-page A / B |dCER| and bad-class agreement for each alias (the real
noise floor); `zwnj_join` counts; picture-label counts; letter-order route and reason; orthography counts; token recall;
completion tokens; dots' Picture flags on the English pages.

## 11. R-143-38 (owner, standing directives for the Farsi work), item by item

1. **Current setup only.** The alias alone is read without production's escalate-once retry and without the R-143-60 swap
   (`[ocr].hybrid_picture_dots_select_arabic = true` today), so alone it reads a setup production does not run. The reading
   therefore LEADS with the canon replay (today's selection rules, today's dots) and states that the escalate-once retry is not
   replayed; the alias verdict follows as the engine's own record.
2. **No decision where a significant share of failures comes from the test or the scoring.** The scoring classes a Persian
   writer may legitimately use (ZWNJ joined or spaced, Persian or ASCII punctuation, markup) score 0 (C1); the dots read scores
   the same pages, the same references and the same rule BEFORE any km-ocr Persian number, so a pack or scorer fault is seen
   and repaired on real output while a repair is still allowed; every bad read names its class; the twin rule keeps a
   failure the English twin shares from counting as a Persian one.
3. **Actual product impact.** The canon view is the impact figure: the text that reaches canon after the swap, beside the
   census of real pages; both as counts, not as a verdict.
4. **No judging Farsi against English.** The fa - en clause is an INSTRUMENT control (same page, same scan, same engine): it
   separates "Persian reading" from "these pages are hard". It is never relayed as "Persian is worse than English by X"; the
   reading gives the Persian figures in absolute terms and the English line only as the control.
5. **Report-only, never blocking Farsi.** Nothing here moves a lever or blocks Farsi; a FAIL is a finding for the owner with
   the route question (C0), never a gate.

## 12. Cost (computed, `proof22/cost-r22.out`)

`km-ocr-dots`: P0 1 + R0-dots 1 + A 48 + B 48 = 98 calls. `km-ocr`: P0 1 + R0 1 + A 48 + B 48 = 98. **Total 196 calls** (r2.1:
195; the dots rehearsal adds 1, L5). Identity reads 16. Engine time about 13 minutes by the code's estimate
(dots about 10 for A + B scaled from the ING-2 dots run, km-ocr about 3; the review estimated 6; an estimate, never a bar). No
new pack, no label round. The runner of section 14 is the remaining build.

## 13. What would invalidate a reading (named in advance; m3)

An alias answering on another family; an image whose sha256 differs from `render-image-sha256.txt`; a compared identity field
that moves within a run (VOID) or between A and B (not pooled); a think block (VOID); an incomplete run; `[ocr].
capture_cut_bodies_dir` set (refused, frozen); a request shape other than the stamped one; a rapidfuzz version other than the
pinned one; and **any edit to this file, to `pages-r2.jsonl`, to the renders or to the r2.1 scorer after a km-ocr PERSIAN
number on these pages exists.** Before that point two repairs are allowed, each reviewed: a scorer repair seen on the EN
answers or the dots answers, as a perfect-transcript irrelevance only (CER 0 on the whole C1 set, no C3 known-bad changes
verdict); and a pack repair seen on the dots read (re-composed, re-rendered, re-pinned, dots re-read). R0's English unit and
the EN half of run A are km-ocr numbers on these pages but not Persian ones: they allow only the scorer repair.

## 14. Owed build (the runner lane, s147-oi868)

A SIBLING module beside `eval/tools/fa_ing_probe_pack.py` that imports the frozen runner and never edits its scoring functions
(the frozen legs' self-test stays byte-identical). It owes: an `ocr-route` leg for both aliases reading `pages-r2.jsonl` and the
pinned images (sha256 checked); EN-first unit order; production's post-processing; the r2.1 scorer moved byte-for-byte from
`tools/proof_r21.py` (`score_page_r21`, `masked_ref`, `r21_fold`, `verdict_r21`, `pooled_cer`) with unit tests pinned to
`proof21/c1-irrelevance-r21.out` and `proof21/c3-synthesized-r21.out`, the opcode-distance assertion and the rapidfuzz pin;
R0's mechanics record (the frozen `CHECKABLE_MAX_CER` is not used); the EN control gate; per-run ceilings of 48; the dots leg
with the Picture flag and the floor; a `twin-r21` sub-command for the pooled verdict that refuses a pair whose compared identity
fields differ; the canon replay through `picture_reroute_selection` itself; per-read counts of joined-ZWNJ edits, the longest
deleted run, picture-label lines and decimal-separator edits; R0-dots; the dots edit tabulation of 7.2's classes; and the
section 8.5 tool, BUILT BY THIS LANE (L6) with unit tests pinning L1's counts (16,000 shared pairs in each of the four cells, 4,000
independent), the seed prefix `oi868-r22-real|`, the bad-base rule and "never re-run with more draws". STANDARD code review
(Opus >= 5.5; it checks the 8.5 tool carries L1's pins) and the TST gate with full pyright before the read; the read on the
controller's GO.

## 15. Limits (the imperfection ledger)

1. **A PASS is not symmetric (M5).** On clean authored pages it shows that km-ocr reads route-SHAPED pages; it cannot
   discharge the alias for the real route, where production already loses at least 0.261 (0.270 on pack-shaped pages). A
   NOT-ADEQUATE is informative; a SERVED-ADEQUATELY says the pack does not reproduce what the real pages do.
2. **Tables are not read:** 30 of 132 route text pages carry one, and the failure rate there is 0.500 against 0.255 without;
   the omission-like shortfall sits there (Arabic-letter count more than 10 % below dots' on 6 of 15 kept table pages).
3. **Clean scans:** the light tier is close to a clean print; no stamp over text, handwriting, skew or text inside a picture;
   6+ pictures (10 route pages) not represented; the longest pages under-represented (4 of 24 at >= 1,500 against 35 of 132).
4. **The anchor is clustered:** 20 of the 42 real failures sit in 3 of 28 documents.
5. **17 kept pages carry reversed-order evidence** production does not act on (15 report-only, 2 uncorroborated): evidence,
   not shown to be failures.
6. **No escalate-once retry** in the alias read or the canon replay.
7. **Unread sizes:** 10-20 % failed pages; above 0.010 and below 0.050 errors per letter (0.020 reads 0.93); drops under 40
   characters (a quarter of a paragraph reads 0.929, close to read); omission on fewer than a quarter of the pages. The bad-page count is relayed with its upper bound.
8. **Counted encodings:** the decimal separator as `.`, picture labels, the ezafe forms, an inserted ZWNJ and U+066C stay
   counted (registered, 7.2; tabulated on the dots read).
9. **The proof's error model is synthesized** (rates, sigma, mode mix, twin coupling) until section 8.5 runs on dots' real
   reads; C3's known-good is synthesized until the required dots read supplies the real one.
10. **The verdict reads the alias alone;** what reaches canon is the canon view, which carries no proof.

=== TEST CARD ===
C0 DECISION
  PASS -> record km-ocr's alias verdict and close OI-868's ingestion half; relay the reading in its fixed order, canon view and census first, then the alias verdict, asking the owner nothing; nothing is called discharged for route pages
  FAIL -> file the km-ocr Persian finding in open-items with its failing clauses, bad reads by class and production's per-page disposition, and ask the owner the route question (risk R-F3) with the canon view leading; no lever moves
  NO READING -> name the cause and repair it: before a km-ocr Persian number a scorer or pack cause is repaired, reviewed and re-read at the same sitting; after one, an instrument cause goes to a new revision and an engine cause to the controller for a re-read on the next serve
C1 IRRELEVANCE AUDIT
  IRRELEVANT-PAIRS: a perfect transcript of each of the 48 pinned pages scores CER 0 under every r2 variant at once and under every variant of the review's C1 extension, every ZWNJ dropped and Persian punctuation in ASCII included; the decimal separator and picture labels are registered as counted
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/c1-irrelevance-r21.out#C1 variant all_r2_variants_at_once
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/c1-irrelevance-r21.out#C1 variant zwnj_dropped
  ATTRIBUTION: every bad read names one class (abstained, near-blank, runaway, cer, omission, displacement, layout) with production's letter-order route and reason; the real failed km-ocr page is attributed to letter reversal on both builds and is not an omission
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/real-outputs-r21.out#REAL21 km-ocr-2026-12-10 ocr:fa:01
C2 CORPUS FITNESS
  ITEM AUDIT: every page composed from authored strings only, zero Arabic yeh / kaf in Persian, every page with its English twin, every source string used once, deterministic and pinned, every page one A4 page
    EVIDENCE: eval/reports/session-147/oi868-r2/pack/compose-r2.out#COMPOSE AUDIT arabic_yeh_kaf_in_fa
  COUNTS: 24 fa + 24 en pages against the n >= 23 the page MEM needs at k = 2; the shapes against the engine-independent census of 161 Picture-flagged Farsi pages
    EVIDENCE: eval/reports/session-147/oi868-r2/proof/nk-table.out#NK p_good=0.03 p_bad=0.25
    EVIDENCE: eval/reports/session-147/oi868-r2/census/route-shape-census-all.out#pages where dots read >= 50 characters
C3 PASSABILITY
  KNOWN-GOOD PASSES: a synthesized pair from the pinned references (R-139-13) at 0.010 per letter with every legitimate variant and one reversed fa page passes the whole r2.1 rule; the real known-good is the required dots read of section 9, scored by the same rule before any km-ocr Persian call
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/c3-synthesized-r21.out#C3 KNOWN-GOOD r21 fa at 0.010 per letter
  KNOWN-BAD FAILS: a synthesized pair with half a paragraph silently dropped on six fa pages fails the whole r2.1 rule; so do six reversed pages, three runaway plus three reversed, and 0.060 per letter on every page
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/c3-synthesized-r21.out#C3 KNOWN-BAD r21 six fa pages with half a paragraph
C4 REPEATABILITY
  P_SAME_KNOWN_BETTER: 0.9573
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/cells/cell-known_better_s10-shared.out#CELL known_better_s10 model=shared
  P_SAME_KNOWN_WORSE: 0.9514
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/cells/cell-omission_first-shared.out#CELL omission_first model=shared
  RERUN: the real twin reads that exist, re-scored: dots A and B keep every page's bad class on 20 of 20 frozen plain pages and km-ocr's ocr:fa:01 is bad on both builds; the required dots pair adds the real twin on these pages before any km-ocr Persian read
    EVIDENCE: eval/reports/session-147/oi868-r2/proof/noise-floor.out#NOISE real dots A/B
  DETERMINISTIC SCORING: the r2.1 scorer, the C1 and C3 sets and a proof cell, each run twice in separate processes, byte-identical
    EVIDENCE: eval/reports/session-147/oi868-r2/proof21/determinism-r21.out#DETERMINISM-R21 c3 twice
STAGING
  ZERO-COST: C0-C3 and the sizing proof are shown at zero model cost on the pinned references; the read costs 196 calls (dots 98, km-ocr 98), computed
    EVIDENCE: eval/reports/session-147/oi868-r2/proof22/cost-r22.out#COST TOTAL calls=196
END TEST CARD
