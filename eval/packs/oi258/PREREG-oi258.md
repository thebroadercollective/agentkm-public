# PREREG-oi258 — the line-structured OCR reference and the dense-list drop detectors (OI-258, W9-A A-13)

**Status:** DRAFT until the controller takes the annotated tag `oi258-prereg-r1` on the commit carrying this file. After the
tag, this file is FROZEN: `eval/tools/oi258/reading.py` and `validate.py` refuse (exit 3) when it differs from its content
at the tag. No authored reference is read before the tag; hand-backs are COUNTS ONLY until then (D-IMPL-322 form).
**Mandate:** S117-Q042 (owner: "schedule is for pre-ingest"). **Plan:** `eval/reports/session-118/lanes/ocrref/PLAN.txt`
Rev 3 (Fable r1 NOT READY, r2 READY WITH NITS, folds ledgered there). **Report-only:** no PASS/FAIL verdict, no
`km.strata_gates` row (D-IMPL-278 decision 1). A detector deployed as a mint-time guard is NOT implied — §8 frames the one
owner decision the reading feeds.

## 1. Question and construct

OI-258: a list page (references, TOC, navbox) whose OCR output silently OMITS interleaved entries at high confidence.
The construct is **ABSENCE** of an entry from the OCR text on a page the OCR otherwise read well — not misrecognition
(DEGRADED, reported beside it) and not scan damage (the same-page noise control, §4.3).

## 2. Substrate and serve of record

- OCR output: TODAY's PageText (the E-final serve, gpu-host; km-ocr-dots + the incumbent km-ocr through the production hybrid),
  captured outside the reset's reach at `/srv/km/derived-w9a-capture/pagetext` (sha list
  `eval/reports/session-118/capture/derived-w9a-capture.sha256`). No plane call.
- Page images: the exact PNGs the OCR stage consumed, captured to `/srv/km/derived-w9a-capture/rasters/` (sha list
  `eval/reports/session-118/lanes/ocrref/probes/p04_capture.sha256`, sha256
  `ccfdc5b05cc510f0533f120d437eb8b3b168c4167307fe100c52059649d25b4a`), rendered at `[ocr].dpi = 200` EXCEPT the BPC1-on-DCT
  embedded-stream path (`src/km/ingest/parse.py:1482`), which decodes the embedded image at its own resolution — one document
  (82d227d129e0…), whose 5 frozen S3 pages carry a long side < 1600 px (`p07_raster_and_silver.json`
  `frozen_raster_long_side`; per-page dims in `frozen_raster_dims`). Those S3 pages are labelled "low-res raster" in every table.
- Exact text reference: the scan-sim's per-page pdftotext transcript (`eval/tools/render_scan_sim.py:30-34`).
- Transfer: the re-ingest OCR runs on a different placement (R-118-1). The reading transfers as a STATISTICAL estimate only
  if the controller's W9-B assert finds the same engine-reported roots and five-key attestation; never per page.

## 3. Frozen strata, exclusions, canaries, reference authoring

Frozen by `eval/reports/session-118/lanes/ocrref/probes/p03_freeze.json`
(sha256 `fcba1ec469104c98113476442e5e0ac2ef7eff6a168084bbef867c544fe30afb`), `page_list_sha256` (sha256 of the sorted ids
joined by newlines):

| list | pages | docs | page_list_sha256 | selection |
|---|---|---|---|---|
| S1 | 84 | 27 | `92abf129d61a8e90ca3c2b9ed775c2965a0c34e2320d65578645bf43b4ecf60e` | REF side, MARKER-VISIBLE lists only (no bullet list by construction) |
| S1b | 9 | 5 | `24720641628ef4fe648b66e228d3f9d5dc3c64619607dad88354958c0e6cd72b` | PDF twin page, twin PageText `source == "native"` only |
| S2 | 95 | 39 | `f52c0b6889280e58aca9ca0457bd8e4e5ea3e05d7d5832d7e78241567bcbcdee` | OCR side among ref pages — OCR-conditioned (biased) |
| S3 | 14 | 5 | `fc0c8503bb64a617e4bfd59cc46b96da3dc35350e7b64862c0cb78f420de45ef` | no reference, OCR side — OCR-conditioned; real scans |
| C1_resegment | 6 | — | `fd4c3566d97dc6b938e316ac9d19ca6878249c579879e5ab005b358c6e566940` | S1, light/medium first, sha256(page id) order |
| C2_blind_transcribe | 10 | — | `f511cc5d242a49fbd0251af95d17556d79dbd16cd0acc7a1e66550c5f31b7303` | the next 10 of the same order |

- Selection rule (p02): ENTRY / TOC regex; SELECTED iff (entries >= N and entries/non-blank lines >= F) OR the longest list block
  (<= 2 non-entry lines between) >= 8; REF side F=0.30 N=8; OCR side F=0.60 N=12.
- Exclusions: `excluded_empty_transcript` 34 pages (a transcript with no character 4-gram after normalisation),
  `excluded_unmanifested` 2 pages.
- Alignment suspects: `alignment_suspect_ocr_join` = 1bf95d7a1296…:0014 (a neighbour OCR page covers the transcript > 0.2
  better) — reported, NOT scored; `alignment_suspect_twin_join` = 8f3b2289f959…:0003 (rule: the twin page covers < 0.6 of
  the transcript, OR a neighbouring twin page covers it at least as well — r3 NIT-5) — kept in its stratum, dropped from the
  twin floor arm.
- Residual blind spot: a bullet list on an HTML-sourced scan-sim page that the OCR also lost is selected by no side.
- Language per page: `p08_page_meta.json` (sha256 `9a50458a3912dc41162473a6ece05096508716f63ab2cff5b214319b79790077`) — every
  frozen page has a language CODE (`und` included; the by-language table carries an `und` row).

**Authoring** (controller-dispatched agents, after the tag). Packs built by `eval/tools/oi258/packs.py` under the lane's
gitignored `local-only/packs/` (index `p09_packs_index.json` sha256 `444c21f801d0cfe7397b3b8c5a342da1bd963fbaaf5905d74fcdc6be6ec78ae8`;
per-file sha256 `p09_local_only.sha256` sha256 `5a1da579b59b27d08a26fedf83fe37dd76852e4ee4775df0b0d71099769f3734`, 267 files): R-A
188, C1 6, R-B 14, C2 10.
- R-A (S1, S1b, S2): rubric `eval/packs/oi258/rubric-segment.md` (sha256 `4d38a849…d707d276`, full sha in the pack). The agent
  SEGMENTS the exact transcript by line id; no text. Mechanism (`check.check_ra` + the transcript re-hash in `validate.py`):
  every id exists, is non-blank, is used once, only the contract keys; entries are rebuilt BYTE-EQUAL from the transcript.
- R-B (S3) and C2: rubric `eval/packs/oi258/rubric-transcribe.md` (sha256 `794a0831…0303c25db`, full sha in the packet). Raster
  only. Each packet is a SELF-CONTAINED directory `packs/<run>/<packet_id>/` = {`packet.json`, `<packet_id>.png` (a hash-verified
  copy of the captured raster), `rubric-transcribe.md`}; `packet_id` is OPAQUE (sha256 of run + page id, 16 hex) — the packet
  names neither the document nor the page; the id -> page map `packs/rb-map.json` is never given to an agent.
  `packs.rb_packet_clean` refuses a packet with a key outside the whitelist, any OCR line of >= 20 normalised characters, or any
  64-hex document sha or host path (`/srv/`, the capture tree, corpus-prep, local-only) outside its content-hash fields.
- DISPATCH ENVIRONMENT (r3 MINOR-2; the controller's act, stated here so it is frozen): an R-B or C2 agent runs in a working
  directory holding ONLY its packet directory's three files, with NO access to the repository, the capture tree, corpus-prep or
  any other pack; its output goes to `outputs/<run>/<packet_id>.json`. A C1 agent receives only its C1 pack + the rubric and
  never a path into `local-only/outputs/`; R-A and C1 runs are different agents that never see each other's output.
- Report-only tell (`validate._verbatim`): the share of R-B / C2 entries (>= 20 normalised chars) whose text equals a
  normalised OCR line of that page — a blind transcription that reproduces the OCR verbatim is the circular known-worse case;
  reported, never gated.
- Structure check (`check.structure_ok`): a page whose transcript list block is >= 8 must carry >= ceil(0.5 x block) entries;
  a failing reference is excluded and counted.
- Canaries: C1 = a second blind segmentation of 6 S1 pages -> entry-count agreement + boundary F1; C2 = blind R-B-style
  transcription of 10 S1 pages -> R-B's entry recall against the exact reference (coverage >= 0.80) = its miss rate on SCAN-SIM
  damage; the real-scan (S3) miss rate is UNMEASURED and S3 figures carry that label.
- Known-worse REFERENCE arm: lane O's single-line Fable silver on the frozen pages that carry one — S1:
  5d7e9cd3d3c5…:0015, 7355cfc54985…:0006, e3b8d244699c…:0008, …:0009, …:0010 (`p07` `frozen_pages_with_single_line_silver`;
  S1b 2, S2 25 more) — every such page with a transcript block >= 8 must FAIL the structure check (`validate.silver_arm`).
- OI-433 synthetic-dots `dense_list` pages (`eval/synthetic-dots/README.md:22`, declared gold): an extra known-good arm ONLY if
  the controller's W9-B dots arms produce their OCR; otherwise recorded "not available", never substituted.

## 4. Matcher M, bands, noise control (`eval/tools/oi258/match.py`)

4.1 Normalisation: NFC; end-of-line hyphenation joined; per-line list markers and markdown stripped; casefold; whitespace
collapsed. Coverage = share of the entry's character 4-grams present in the page's 4-gram set (order-free). An entry with no
4-gram is `TOO_SHORT` (counted, never a drop).
4.2 Bands: ABSENT < theta_abs = 0.30; DEGRADED [0.30, 0.80); RECOVERED >= theta = 0.80. Sweep theta_abs {0.2, 0.3, 0.4} x theta
{0.7, 0.8, 0.9} reported beside the primary.
4.3 Same-page noise control: floor = median coverage of the page's prose lines (>= 30 normalised characters, >= 3 lines), else
the median of its non-ABSENT entries ("entry-floored"; "non-ABSENT" at the theta_abs of the sweep cell being read — r3
NIT-1), else "no-floor". A page is READABLE iff floor >= 0.80. A DROP = an ABSENT
entry on a READABLE page. A non-readable page is "damage-dominated, no reading", counted by stratum and tier.
4.4 Entry-length strata on every C1/C2 table: < 30 / 30-80 / > 80 normalised characters.

## 5. Detector candidates (`eval/tools/oi258/detectors.py`; inputs = OCR markdown + raster, never the reference)

- D1 ORDINAL-GAP: a block of >= 4 numbered entries (<= 2 non-numbered non-blank lines between; a `1` restarts) with any step
  != +1 flags the page.
- D2 LINE-BAND DEFICIT: Otsu-binarised raster; a pixel row is a text row when its ink fraction >= max(0.01, p10 + 0.3 x (p90 -
  p10)) of the page's row profile (rule chosen on NON-FROZEN pages only, `probes/p10_band_calibration.json`; D2 is WEAK on
  heavy/severe — band count within +-30 % of the printed line count on 0.277 / 0.398 of calibration pages — so it is read by
  tier, light/medium first); runs shorter than 0.35 x the median
  run are noise; r = OCR non-blank characters / bands; flag iff r <= the 0.10 quantile (numpy "lower") of r over the document's
  OCR'd pages; a page with 0 bands abstains, and the whole document abstains when fewer than 4 of its OCR'd pages have a band
  count >= 1 (r3 NIT-3). The calibration set is `p10` `calibration_page_list_sha256`
  `7e32ead08294f73bd2707c6456a7ab333b00cb120128d6a2f8746b67751ec4f4` (504 pages, 46 documents, 0 frozen or canary pages): the
  frozen documents' OTHER pages — disjoint pages of the same documents, the nearest legitimate neighbour for a
  document-relative detector, NOT an independent sample (r3 NIT-6). The rule is a TRADE-OFF: best of four on heavy / severe,
  0.011 / 0.070 below a fixed 1 % floor on light / medium, where that floor collapses to one band on speckled scans.
- D1_or_D2.
- Pre-registered EXPECTATION (not a criterion): D2's planted recall at k=1 ~ its base flag rate (~0.10), low at k=3, only k=8
  expected to separate; D1 sees a planted numbered removal that leaves a gap.

## 6. Criteria (report-only)

**C1 INCIDENCE** — per stratum (S1 first; S1b, S2, S3 beside, never pooled): readable / damage-dominated / no-floor pages; drop
pages and share; entry DROP and DEGRADED rates on readable pages; by length band, tier (light/medium first), route, category,
language; the rule-of-three upper bound when there are 0 drops.
- (a) moved by: the OCR omitting list entries.
- (b) also moved by: theta_abs / theta / normalisation (swept); segmentation errors (C1 canary); page-edge entries; scan damage
  (the noise control); route mix; S1's marker-visible restriction; S2/S3 selection bias; entry length.
- (c) computed by `reading.run` over frozen inputs: floors — self arm (reference vs itself; 0 ABSENT by construction), twin arm
  (the twin's native PageText; false-ABSENT rate), OCR prose floor (share of light-tier S1 prose lines read ABSENT on readable
  pages), empty-text arm (all ABSENT, ceiling 1.0).
- (d) known-worse arms (seed 258): PLANTED DELETION k in {1, 3, 8} of RECOVERED entries on zero-drop readable pages (the OCR
  lines covering >= 60 % by the entry's grams removed) — M must read them ABSENT; PLANTED SUBSTITUTION k in {1, 3} (evenly spaced
  letters of the entry's OCR lines replaced by U+00A4 until coverage < 0.80; a page where the entry falls to ABSENT first is
  "unattainable", counted) — must read DEGRADED, the band confusion reported per length band; SHUFFLED (another document's OCR
  page) — near-total ABSENT.

**C2 DETECTOR RECALL / PRECISION** — readable pages, truth = ">= 1 DROP" (ABSENT only), D1 / D2 / D1_or_D2 per stratum: TP FP FN
TN abstain, recall, precision, flag rate; baselines always-flag (recall 1, precision = incidence), never-flag, random at the same
flag rate (recall = flag rate, precision = incidence).
- (a) the detector's signal tracking real absences. (b) natural incidence (~0 => natural recall UNMEASURABLE, never read as
  1.0); D2's document-relative quantile; the bands. (c) the baselines above + §5's planted expectation. (d) planted deletion
  detection vs untouched copies; on planted SUBSTITUTION a detector should NOT fire.

## 7. Outputs

`reading.py` writes one JSON (counts and rates only; no text) — committed with the input shas; its first act after the tag gate
is the raster-set assertion (exit 4 on any missing or changed frozen/canary raster). `validate.py` prints the counts-only
validation + canary + known-worse-reference summary. Relayed by the controller after the Fable review.

## 8. CONSUMER rule (the one reset-GO decision; evaluated by `reading.consumer`)

Population: S1 light + medium READABLE pages. PROPOSE A WARN-ONLY GUARD with detector X in {D1, D1_or_D2} iff ALL hold:
1. natural DROP pages >= 2;
2. on >= 20 planted pages (k = 3 deletions, seed 259), X's planted page recall >= 0.80 AND >= X's untouched flag rate + 0.30;
3. X's flag rate on untouched (zero-drop) pages <= 0.10;
4. on >= 10 ATTAINABLE planted-substitution pages (k = 1, seed 259; the attainable count is reported), X's flag rate <= its
   untouched flag rate + 0.05 — fewer than 10 attainable pages => condition 4 FAILS (r3 MINOR-1: never vacuously true);
5. X flags >= 1 natural DROP page (natural recall reported with its n).
When both D1 and D1_or_D2 satisfy all five, the proposed X is the simpler detector, D1 (r3 NIT-4).
Otherwise the outcome is `REPORT_ONLY_IN_WAVE_9` (the guard question, if any, moves to W9-E on the re-ingest's own OCR). A
proposed guard is WARN-only — a ledger/degradation class that notifies the admin; never a quarantine, never a flag on what is
minted; it needs its own build + full gate + persisted marker in the W9-B window before W9-C, or the slip is recorded.
A second, offered consumer (not part of this reading): a W9-B by-route serve check on the R-118-1 placement.

## 9. Pinned code

`eval/tools/oi258/{match,detectors,check,packs,validate,reading}.py` at the tagged commit — ENFORCED (r3 MINOR-3):
`reading.tag_gate` (used by both CLIs) byte-compares `git show oi258-prereg-r1:<path>` with the working file for this PREREG AND
the six modules (`reading.PINNED_CODE`) and exits 3 on any difference, so a post-tag change to the instrument is by construction a
new pre-registration. Unit tests `tests/unit/eval_tools/test_oi258.py` (synthetic data only).
