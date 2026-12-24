# PREREG — OI-334 side (A): the offline demonstrated-effect leg of the N1b LaTeX normaliser (v1) — DRAFT

**Status: DRAFT (lane OI334-B, session 126).** It becomes the pre-registration of record only when the controller's
annotated tag `prereg-oi334-side-a-v1` is on the main commit carrying it, after the controller's Fable pre-execution review
(D-IMPL-183). Until then the held-out half is NOT scored: the leg's own door (`python -m oi334.side_a_leg leg`) refuses
without the tag, and every number below is a RULE fixed in advance or a DESIGN-HALF reading already on record.

Governing plan: `eval/reports/session-126/plans/oi334/PLAN.txt` r2 (READY TO BUILD; reviews `REVIEW-fable-r1.txt`,
`REVIEW-fable-r2.txt`, the controller fold in commit 4557ded51), Row 2. Governing ruling: R-122-12 (side (A) "LaTeX
normalisation at the dots-OCR source" FIRST with an offline demonstrated-effect leg, D-IMPL-191). Row 1's reading of record
(side (B) NOT MEASURABLE, dark by R-122-12's default) is `eval/reports/session-126/oi334/row1/READING.txt`; nothing here
re-opens it. Code cites are stamped @51ad4cf95 (main at the build; `git diff --stat 7f19390fc 51ad4cf95 -- src km.toml
migrations` is empty, so the plan's cites hold).

## 1. What is tested, and what a PASS licenses

Does rendering the dots-OCR LaTeX of a page's canon as Unicode (N1b) let the PRODUCTION locator find quotes the extractor
already wrote but that failed grounding because the model quoted RENDERED maths (`≤`, `∈`, `ℝ`) where canon holds LaTeX
(`\le`, `\in`, `\mathbb{R}`)? Offline: the model's quote is held fixed and only the source text changes, so the leg
ESTIMATES the deployed effect and never measures it (plan C2 (b)). A **PASS** licenses Row 3 (the production normaliser
behind a km.toml-only lever, code default OFF) and the model-plane confirmation on a CLONE (plan Row 2 "Then"). A **FAIL**
closes side (A) as "no demonstrated effect" and goes to the owner as a reading, never a retry.

## 2. Frozen inputs (pinned by file sha256, section 9)

* **PR** — Probability_Review.pdf (doc ebbcb0d7), its S6 claim capture `claimcapture.v1` run 577ba2d7 (local-only, never
  committed): 637 claim records (grounding_failure 488, kept 137, overlap_dropped 12) and 27 chunk records carrying full
  chunk text (chunk text == the canon slice for 27/27 chunks at the build).
  * DESIGN half = even chunk seq: 14 chunks, 378 claims, 288 failures, 84 kept. Read by planning probes p04/p07/p11/p12/p13
    and by this lane's self-check only.
  * HELD-OUT half = odd chunk seq: 13 chunks, 200 failures. Read ONLY by the leg of record, once.
* **02fc8976** — crypto_en_sha-fips180-4.pdf (standard, 18 dots pages), capture run 24fa7482: 126 grounding_failure, 49
  kept, 31 overlap_dropped, 18 chunks. A second, CROSS-DOCUMENT held-out arm, scored once, REPORT-ONLY (section 6).

## 3. The arms and the locator

| arm | normaliser of the chunk text | role |
|---|---|---|
| N0 | identity | floor (every captured failure is tier none, so N0 rescues 0 by construction) |
| Nnaive | strip every backslash and brace (`n1b_rule.naive`) | KNOWN-WORSE normaliser |
| N1b | `n1b_rule.n1_scoped` (section 9 sha) | the CANDIDATE |

* **N1b** = the closed LaTeX -> Unicode/plain table of `eval/tools/oi334/n1b_rule.py` (relations, operators, Greek, function
  names, `\frac{a}{b}` -> `a/b`, `\mathbb{R}` -> `ℝ`, `\sqrt`, single-char superscripts, deletion of
  `\left`/`\right`/`\begin`/`\end`/`\tag`/spacing) applied ONLY to lines carrying a v1 TeX token
  (`km.ingest.formula_density.TEX_TOKEN_RE`, src/km/ingest/formula_density.py:35@51ad4cf95, pattern pinned by sha); every
  other line byte-identical; line count preserved; an unknown command is left as is. The file is the planning draft
  `probes/n1_draft.py` (sha256 dc4bc52ced74b700a32e858d0dec1eab55b1a2ee2bf926bbd265cd09c7982f5b, byte-identical since
  92af9c66b) re-laid out with no semantic change: `tests/unit/eval_tools/test_oi334_side_a.py` pins table and output
  equality with the draft.
* **Locator** = the PRODUCTION ladder `km.claims.extract._locate_quote` (src/km/claims/extract.py:1482@51ad4cf95: unique
  exact find -> one-space ws -> stripped ws -> punct fold, each requiring a UNIQUE match) over N(chunk text) with the
  model's quote UNCHANGED (source-side normalisation). Pinned by `locator_fingerprint_sha256`: sha256 over the source of
  `_locate_quote` and the transitive closure of the module functions and constants it reads (section 9).
* A "both-sides" variant (N applied to the quote too) is REPORT-ONLY.

## 4. The readings (held-out half, all counts)

Computed in this order by `leg_readings`:

1. **The seen-5 exclusion.** The planner's one local-only sample (`plans/oi334/local-only/samples-pr-fail.txt`, sha256
   693b20e6b263153a5f99f25d9ece7cff506a0c28d3c94c15a6156f123cfea0f3) drew 14 failure records by
   `random.seed(1); random.sample(fails, 14)` over ALL grounding_failure records in file order, BEFORE the parity split was
   fixed. The leg re-derives the draw (never reads the file): 5 of the 14 are held-out records and are EXCLUDED.
   Denominator of reading (i) = 200 - 5 = **195**. (Build check, report-only: in the main checkout all 14 re-derived
   quotes occur in that file and its sha matches.)
2. **The ceiling, BEFORE any arm scores**: the count (and share) of the 195 whose quote carries a Unicode maths character
   (p04's class `TEXQ`). Design half: 131 / 288 = 0.455.
3. **The N0 kept-quote locator baseline FIRST** (plan MINOR-2 gap 2): held-out kept quotes locatable under N0, then each
   mutated (section 5) and located again; the mutation SHAPES that still locate are the locator's tolerance.
4. Per arm: rescued (a failure whose unchanged quote `_locate_quote` now finds in N(chunk)), rescued carrying Unicode maths,
   false-rescue control hits / shapes / CHARGED count, the control's permissive known-worse count, rescued by exact find vs
   tolerant tier only, rescued whose exact quote is NON-unique in N(chunk) (report line; the ladder refuses a non-unique
   match), kept locatable / mutated still located, kept unlocatable by quote and by N(quote) (report-only: a re-extraction
   would quote the normalised text), both-sides rescued (report-only).
5. **Reading (i)** — the PASS reading: N1b over all 195.
6. **Reading (ii)** — REPORT-ONLY, the leak-excluded reading (plan MINOR-1; biased LOW by its asymmetric exclusion — it drops
   rescues on shared ranges but never failures there, branch review NIT): drop from numerator and denominator every
   held-out failure whose quote is byte-identical to a design-half failing quote (1 such failure is on record, p12), and
   every RESCUED failure whose rescued span lies on a canon range shared with a design (even) chunk. The rescued span is
   mapped to canon at LINE granularity (N1b preserves the line count: the original lines the span touches, offset by the
   chunk's char_start) and excluded if that range INTERSECTS any even chunk's range — conservative (it excludes at least
   every span lying inside a shared range). Its denominator is computed after rescue and reported with it. A PASS whose
   (ii) rate is below 0.10 is reported as such to the owner.
7. The 02fc8976 arm (section 6).

## 5. The PASS rule (pre-registered conventions, not measured noise floors)

On the HELD-OUT half, reading (i): **N1b rescued / 195 >= 0.10 AND N1b rescued >= 3 x Nnaive rescued AND N1b's CHARGED
false-rescue control = 0.** Otherwise FAIL.

* The 3x leg is VACUOUS when Nnaive reads 0 (3 x 0 = 0); the 0.10 floor then carries the rule alone — stated.
* **False-rescue control**: each N1b-rescued quote is mutated by p04's rule (first digit +1 mod 10; else the first of
  ≤<->≥, ∈->∉, λ<->μ, σ->μ, ∞->0; else the first letter's case swapped; else `#` appended) and located again in the same
  N1b(chunk); a hit is a false rescue. **Attribution** (plan MINOR-3): a hit whose mutation SHAPE also hits on the N0
  kept-quote baseline (step 3) is the LOCATOR's tolerance — recorded, NOT charged; every other hit is CHARGED to N1b. A
  charged hit reads FAIL as pre-registered; striking the table entry that produced it is done on the DESIGN half only, and
  its re-score on the held-out half is a SECOND leg under a NEW PREREG sha, said plainly to the owner — never a silent retry.
* **The control can fail** (F-s124-1): a PERMISSIVE locator (case-fold; digits and the mutated glyph set dropped) still
  locates 40 / 51 mutated design-half N1b rescues (p13); the leg reports the same count on the held-out half.
* **The rule is checked both ways BEFORE the held-out read** (F-s124-1): on the DESIGN half's frozen readings it must PASS
  N1b (51 / 288 = 0.1771, Nnaive 3, charged 0) and FAIL N0 (0 / 288) and Nnaive as candidate (3 / 288, 3 < 9). The leg
  refuses to read the held-out half unless the self-check (section 7) is equal by key and this holds.

## 6. The 02fc8976 cross-document arm — REPORT-ONLY

Scored once with the same arms, locator, control and baseline over all 126 failures / 49 kept (no split), with its own
ceiling count. No verdict word is computed for it: its mean cfr (0.114) is under the 0.18 soft flag, so it measures
MECHANISM REACH (does N1b rescue formula-caused failures on a different document, model run and LaTeX source), not the
known-worse outcome. It is a KNOWN-BETTER member by Row 1's predicate (fls 0.1425 < KB max 0.2353; plan NIT-1').

**Exposure of 02fc8976 before this PREREG** (plan MINOR-1', verbatim list): p11 ran the Unicode-maths class regex over all
126 of its failing quotes (a class COUNT, 0.4206); p12 applied N1b to its 20 PageText pages (a page-change COUNT, 10
change); r1's p06 / p07 aggregate reach counts included its pages (p06 ran 02:46:32, n1_draft finalised 02:47:18, so the N1
-> N1b scoping decision post-dates aggregate change counts that include its pages). No quote of it was located or rescued;
the N1b table did not move after it (n1_draft.py byte-identical since 92af9c66b). This build lane read its file sha256 and
record-type counts only. It is still a clean held-out for QUOTE-fitting.

## 7. Leak exposure of the PR split (plan MINOR-1; p12, ranges and quote equality only)

7 of 26 adjacent chunk pairs overlap in canonical char range (the chunker's 15 % overlap); 1,479 of the held-out half's
15,109 chunk chars (0.0979) are shared with design-half chunks; 6 of 13 held-out chunks carry a shared range, and 120 of the
200 held-out failures sit on such a chunk (a chunk-level upper bound on span-level exposure); 1 held-out failing quote is
byte-identical to a design-half failing quote; 5 held-out failure records were SEEN in the planner's sample (section 4.1).
Both halves are one document, one model run, one LaTeX dialect: the split guards against fitting the table to specific
QUOTES, never against "N1b was designed on this document". Hence reading (ii), and the 02fc8976 arm.

**Self-check** (`python -m oi334.side_a_leg selfcheck`, DESIGN HALF ONLY plus these structural counts): re-produces 52
keyed readings and compares them BY KEY to `eval/packs/oi334/selfcheck-expected.json` (sha in section 9), whose every value is
a committed planning-probe output (p04 / p07 / p12 / p13; the test `test_expected_file_equals_the_planning_probe_outputs_by_key`
parses those `.out` files and pins the equality). At the build: equal on every key.

## 8. Construct validity of C2 (held-out rescue), from the plan

(a) moves with how many failed quotes are LaTeX-rendering mismatches N reproduces; (b) also moved by the locator's tolerant
tiers, which chunks fall in which half, per-pass paraphrase variance, the fixed-quote offline design, and the split's leak
(section 7, reading (ii)); (c) floor 0 (N0), ceiling = the held-out Unicode-maths count (section 4.2, computed before
scoring); (d) separates on the design half: N1b 51 vs Nnaive 3 vs N0 0; mutation control on N1b 0 / 51 with the N0
locator baseline 0 / 84 and the permissive known-worse locator 40 / 51; synthetic known-better (a LaTeX line and its rendered
form) N0 False / N1 True. Two gaps stated: N1b-specific collapses (`\dots`/`\cdots`/`\ldots` -> `...`, `\epsilon`/
`\varepsilon` -> `ε`, `\left`/`\right` deletion, `\mid` -> `|`) can render distinct sources identically (the non-unique
report line); a control hit can be the locator's tolerance (the attribution above).

## 9. Pins (machine-read by the leg's door; `pins` sub-command prints the computed set)

The door (`prereg_tag_refusal`) requires: `git describe --tags --match prereg-oi334-side-a-v1` names the tag; this file's
bytes at HEAD equal its tagged bytes; no `instrument_paths` path differs between the tag, HEAD and the working tree (an
untracked file included). Then every pin `compute_pins()` emits must equal this block (the `pass_rule` and `seen_draw` entries are
NOT emitted by `compute_pins()`; they are frozen by the instrument paths above and by the test that pins the file equal to the code —
branch review MINOR-1, reworded before the tag), the self-check must be equal by key and the
criterion both ways OK, and the run root must not exist. Run (after the tag, main checkout):
`PYTHONPATH=src:eval/tools .venv/bin/python -m oi334.side_a_leg leg --out eval/reports/<session>/oi334/leg-<utc>` — outputs
are COUNTS ONLY (START.json, RESULT.json).

<!-- PINS-BEGIN -->
```json
{
 "prereg_tag": "prereg-oi334-side-a-v1",
 "instrument_paths": ["eval/tools/oi334", "eval/packs/oi334/selfcheck-expected.json"],
 "n1b_rule_sha256": "de882cdab617d2ec65f56602dac7f2d004ff74631682e2041b045a43e694ce62",
 "tex_token_re_sha256": "b674e7f0527d65ff309aa6e228ff653377cc5553a3e9b3ee407454c53fe400df",
 "locator_fingerprint_sha256": "1c1ef157e57c0b34c5d78a495c3e78746fab6b87c8f876bee8a836341807aba6",
 "selfcheck_expected_sha256": "5541db487a30d56bc2bd9eaa74ef192cfbc66d7f3259c2f1fb2783e7763ceaad",
 "capture_pr": {
  "path": "/srv/km/derived/claimcapture/f4/f41be0e366791e070a40aad4bd3fb4962d20da7ee3a97fe6eed45cd2f7793c67/577ba2d7-673a-49c0-963f-b019a423ed3d.jsonl",
  "sha256": "e6205f75af22aa571c23ecd0b102468e46a91f5f83d1c95d55109aa094d5b1b2"
 },
 "capture_02fc8976": {
  "path": "/srv/km/derived/claimcapture/31/317f052b4f954dd52bb0dadaef7c73f9bb680ea1c3582addd2ce02932b950b5d/24fa7482-9c9a-4af6-9aec-075ea9f4e1f2.jsonl",
  "sha256": "095afe8f7ed094b4a094096f30c04bbea8f68084e46607284216d0fbc2383481"
 },
 "pass_rule": {"floor": 0.1, "ratio": 3, "control_max": 0},
 "seen_draw": {"seed": 1, "k": 14, "file_sha256": "693b20e6b263153a5f99f25d9ece7cff506a0c28d3c94c15a6156f123cfea0f3"}
}
```
<!-- PINS-END -->
