# PREREG — OI-341x: the SUPERSEDING cross-language retrieval pack (real corpus)

## Rev 4 — DRAFT, NOT PINNED (session 145, lane s145-rekey; Wave 10 charter c:707; OI-698, OI-702)

> A FORK of `eval/packs/retrieval-silver/PREREG-oi341x.md` (sha256 1f7035bc173c9a07f025eb07a19d964731e626d2aab40250d8a961f1d304cc9f, the bytes the session-133 round read and the
> oi402s1 / repool kits pin): that file is NEVER edited; this draft is the next PREREG-oi341x revision. Where Rev 4 conflicts
> with Rev 3, **Rev 4 governs AFTER its own tag**; until then Rev 3 (and every reading it governed) stands as read.

**R4.1 (OI-698) `r_count_seeded_unjudged: "miss"` is REGISTERED in the §D.0 params block.** The R-132-12 (2) seeded
known-good refills one slot past the head from the first slot the real arms never selected; on a pool labelled to the real
selections' depth that refill can be unjudged, and one unjudged refill made the round-133 seeded check UNREADABLE (NO READING;
eval/reports/session-133/rrun/run-main/records/S12-read.txt). With the key, an unjudged refill is read as a judged
NON-relevant chunk (`oi341x_fliprules.SEEDED_UNJUDGED_KEY`, the only policy `SEEDED_UNJUDGED_POLICIES = ("miss",)`), and the
pincheck's 'seeded refill coverage' class names the exposed slots. **DISCLOSURE (the row's own condition): this change was
made AFTER the round-133 outcome was known** (R-133-17 «fix owed before the next tag»; the fix merged `c97227b16` after the
R-133-17 top-up re-read; Fable `REVIEW-fable-seedfix-r2.txt` MERGE). It touches only the seeded live check; the REAL reading's
path is untouched (`oi341x_fliprules.py:186` docstring). The Fable review this registration needs (OI-698) is OWED before the
tag and must state the disclosure above.

**R4.2 (OI-702) re-cites.** cite_lint at 1e5576013 read 9 stale cites on the Rev 3 bytes (line drift, not false claims): `_check_rev3`,
`gated_rules`, `check_loaded_strata`, `report_only_r132_8`, `n_movable_capture` / `r_count_n_movable_min`, km.toml `pool_mode` /
`keyword_mode`, `stamp_second_grades`. Each is re-cited in place below to today's line; no claim, key or value moved. The
record: eval/reports/session-145/lanes/s145-rekey/probes/p08_prereg_r4_cites.out.

**R4.3 What Rev 4 does NOT change (stated for the next round's author).** `r_count_strata` still names the W9-F strata
(`w9f-enru`, `w9f-oi341`); the Wave 10 round on the new store (the re-keyed pool of OI-757) needs its stratum names restated
by whoever writes that round's plan. Every other Rev 3 line is kept verbatim.

## Status — Rev 3 **DRAFT, NOT PINNED (session 116, lane L-PR3): Fable fill check r1 folded; the owner's decisions are RULED (R3.8: R-116-12, R-116-13); the controller tags it only after `eval/tools/oi341x_pincheck.py` exits 0 on it (R3.2).** Rev 2 stays pinned by `s113-pin-oi341x-prereg` -> `dbe3a3dca` and governs every reading already taken. **Session 132 (lane RRR, W9F-42; round 4 — owner rulings R-132-8, R-132-11 and R-132-12 folded): the TEST CARD below (owner ruling R-129-13) and R3.9 (amendments A1-A3, the registered movable minimum and R-132-12's two live checks, BUILT into the reader and set in the params block; every owner question RULED) were added; the Fable fill check MUST BE RE-DONE on these bytes, and `scripts/w9/test_card_lint.py --require-review` binds the tag. Still NOT PINNED.** **Session 133 (lane PRF, the W9-F FILL; the Fable r5 GO bound the previous bytes, sha256 7e2fd2d8…5ec87, and is VOID for these): `r_count_strata` names the W9-F strata; R3.2 states that a W9-F pincheck gates the tag on R-COUNT alone (owner ruling R-132-8); the items lane RCB built (lane commits `8375a9f44`, `60abc5832`) are struck from the owed lists; A1 covers every grade >= 2 judgment entering the pack, pass-2 additions included (controller decision, session 133). The Fable fill check MUST BE RE-DONE on these bytes; owner ruling R-133-6 keeps the Fable raters (trust label `fable-silver-real`) — it ruled the rater question only, so it binds these filled bytes as it bound 7e2fd2d8…. Still NOT PINNED.** **Session 133 (lane SIMF; Fable fill check r6 REDESIGN, MAJOR-1/-2): the card's simulations hard-coded the synthetic stratum `enru`, so under the filled `r_count_strata` every replicate read UNREADABLE; the copies under `eval/reports/session-133/simf/` tag the synthetic questions with every `r_count_strata` member (by question index, no random draw) and were RE-RUN on these bytes — every C1 ATTRIBUTION, C2 SIZING / MOVABLE and C4 row is byte-identical to the session-132 record (and, on the 7e2fd2d8 params block, the fixed tools reproduce that record), and the card's C1 / C2 / C4 / STAGING EVIDENCE now cites the re-run outputs. No rule, key or value moved. The Fable fill check MUST BE RE-DONE on these bytes. Still NOT PINNED.**

pinned_tag: s116-pin-oi341x-prereg-rev3

=== TEST CARD ===
C0 DECISION
  (scope, owner ruling R-132-8: the ONLY rule that decides at the W9-F re-read is R-COUNT on the W9-F governed strata — the
  rerank_keep_top 12 question, W9F-45; R-POOL, R-LLMK and R-SEL print REPORT-ONLY; the capture runs the 2 arms R-COUNT reads)
  PASS -> R-COUNT reads flip-recommended: the controller relays it to the owner with the imperfection ledger (R3.9) as a proposal to raise rerank_keep_top from 12 to the document-first count on BOTH config paths; on the owner's yes, a lever commit + full gate + deploy + marker
  FAIL -> R-COUNT reads no-flip: rerank_keep_top stays 12 by evidence; OI-534 and DLL row 4 are closed with the reading recorded and the count lever leaves the W9-F open list
  NO READING -> R-COUNT reads UNREADABLE — including the REGISTERED triggers: the label-free capture's movable count < r_count_n_movable_min 15 (the reader prints it, and pincheck compares it with the registered minimum before the tag and exits 2 below it — built session 133, lane RCB `8375a9f44`; for a W9-F round pincheck gates the tag on R-COUNT alone, R-132-8, R3.2), R-132-12 (1) the built-in known-worse does not fail the rule, R-132-12 (2) the seeded known-good copy does not read use-more (both in the reader, keys set in the params block) — or pincheck exits 2 for any other reason: no lever moves and no reading is relayed; a pass-3 top-up of the unjudged selections (or a re-pool) is run and pincheck re-run before any re-read; OI-534 stays open
C1 IRRELEVANCE AUDIT
  (the reader run on EXISTING frozen outputs — the TAGGED Rev 2 bytes on the session-112/113 pilot inputs; zero model calls; equality is read at the CONTRAST level because every gated pilot-only reading is UNREADABLE)
  IRRELEVANT-PAIRS: capture rows re-ordered, quotes whitespace-padded, and the bridged vs no-bridge alignment map each leave every gated contrast identical, while a RELEVANT change (one grade >= 2 judgment per question demoted) moves them
    EVIDENCE: eval/reports/session-132/rrr/probes/p11_c1_irrelevance.out#C1-IRREL (i) row order shuffled
    EVIDENCE: eval/reports/session-132/rrr/probes/p11_c1_irrelevance.out#C1-IRREL (ii) quote whitespace-padded
    EVIDENCE: eval/reports/session-132/rrr/probes/p11_c1_irrelevance.out#C1-IRREL (iii) bridged vs no-bridge map
    EVIDENCE: eval/reports/session-132/rrr/probes/p11_c1_irrelevance.out#C1-SENSITIVITY (iv)
  ATTRIBUTION: in the CALIBRATED simulation every wrong R-COUNT verdict is attributed by cause: under the draft rule the known-worse false flips are rater false-positive gains past the 12th passage and the UNREADABLE readings are unanchored questions (two non-target classes, at fp 0.014 and 0.03); A1 + A2 + A3, as BUILT in the reader and set in this params block, leave no wrong verdict at either rate (re-run on THESE bytes, session 133 lane SIMF: the simulated questions carry the `r_count_strata` strata; every attribution row is byte-identical to the session-132 record)
    EVIDENCE: eval/reports/session-133/simf/p12b_c1_attribution_cal-w9f.out#ATTRIBUTION-CAL DRAFT known-worse n 124 fp 0.03
    EVIDENCE: eval/reports/session-133/simf/p12b_c1_attribution_cal-w9f.out#ATTRIBUTION-CAL AMENDED-A1A2A3 known-worse n 124 fp 0.03
    EVIDENCE: eval/reports/session-133/simf/refill_compare.out#P12B-REFILL cmp_rows_rc=0
C2 CORPUS FITNESS
  ITEM AUDIT: the carried OI-341 pack's 239 re-keyed judgments all locate on the current store; the 9 visual questions cannot enter this reader (no priority class can be registered for them) and are Bar-1-only; the session-114 en/ru reader inputs are lost in the main checkout (rebuild by recorded sha; not needed for the W9-F round, whose pool is new)
    EVIDENCE: eval/reports/session-131/c2/record/05-verify-rekeyed.out#VERIFY-PACK adapter_located 239 of 239
    EVIDENCE: eval/reports/session-132/rrr/probes/p24_visual_pair_reader.out#(a) visual capture row: REFUSED
    EVIDENCE: eval/reports/session-132/rrr/probes/p13_lost_enru_inputs.out#self-loop symlinks under the s114
  COUNTS: R-COUNT's power is the MOVABLE questions (arm U >= tau count above 12): 10 of 30 on the real session-114 capture (label-free). NEEDED vs HELD is a comparison with a REGISTERED number: r_count_n_movable_min = 15 is a CONSERVATIVE CONVENTION read off the fixed-movable SIZING rows (minimum off): at 2,000 replicates 13 movable already reads p_same 0.957 / 0.966 (known-better, fp 0.014 / 0.03) and 14 reads 0.969 / 0.979, while 15 reads 0.989 / 0.991 and every larger count tested clears 0.95 too — the 400-replicate rows' 0.947 at 13 was Monte Carlo noise at the boundary, and from 15 movable up every SIZING / SIZING2000 known-worse row (rows re-run on these bytes, session 133 lane SIMF, byte-identical to session 132) reads p_same >= 0.998 (15: 400 of 400 and 2,000 of 2,000 no-flip at both fp; 16 at fp 0.03 false-flips 2 of 2,000; 18-41: 400 of 400), while below 15 the known-worse world false-flips in four 400-replicate rows (5, 8, 10 and 12 movable) and in 3 of 2,000 at 14 (grid lines by key: `eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out#SIZING2000 n 42 (P1 21 P2 10 P3 11) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 14 t10_rel 0.0 known-worse`, `#SIZING2000 n 45 (P1 23 P2 11 P3 11) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 15 t10_rel 0.0 known-worse`, `#SIZING2000 n 48 (P1 24 P2 12 P3 12) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 16 t10_rel 0.0 known-worse`); the registered 15 and its basis stand (round 4 had said 'never false-flips', FALSE — Fable r4 MAJOR-1); it is registered in the params block; the reader counts it on the LABEL-FREE capture (before A2, the count pincheck sees) and reads UNREADABLE below it (row MOVABLE K 13). The 124 governed questions (94 non-visual OI-341 + 30 en/ru) would hold ~41 movable — an EXTRAPOLATION of the en/ru stratum's 10-of-30 profile, not a count; the W9-F captures' own movable count is compared with 15 by pincheck BEFORE the tag (R3.9); the visual floor gap (6 < 8) is closed by the 37's re-judge plus a 4-question visual top-up on existing documents (210 carry visual chunks) — no acquisition
    EVIDENCE: eval/reports/session-132/rrr/probes/p25_capture_shape.out#movable (eligible > 12) 10 of 30
    EVIDENCE: eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out#SIZING2000 n 39 (P1 20 P2 9 P3 10) fp 0.014 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 13 t10_rel 0.0 known-better
    EVIDENCE: eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out#SIZING2000 n 45 (P1 23 P2 11 P3 11) fp 0.014 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 15 t10_rel 0.0 known-better
    EVIDENCE: eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out#MOVABLE n 39 (P1 20 P2 9 P3 10) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 400 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 15 n_movable 13 t10_rel 0.0 known-better
    EVIDENCE: eval/reports/session-132/rrr/probes/p20_pack_census.out#original: anchored queries by pair
    EVIDENCE: eval/reports/session-132/rrr/probes/p20_pack_census.out#PK O-3 visual: anchored now 6
    EVIDENCE: eval/reports/session-132/rrr/probes/p21_visual_supply.out#docs_with_retrievable_visual_chunks=210
C3 PASSABILITY
  (a PROXY, accepted as the C3 stand-in by owner ruling R-132-12 (eval/reports/session-132/owner-rulings.txt), with two post-tag LIVE checks that make R-COUNT's own C3 a pre-registered part of its reading: AFTER the tag and before the reading counts, (1) R-COUNT's built-in known-worse (passages taken without the reranker) is read first and must FAIL the rule, and (2) a SEEDED known-good on the round's own real labels — real relevant passages moved from inside the top 12 to just past them (eval/tools/oi341x_seed.py) — read through R-COUNT's own parts must read use-more; either failing is NO READING. Both are BUILT into the reader (keys r_count_kw_must_fail, r_count_seeded_known_good, set in the params block) and were executed both ways on SYNTHETIC fixtures only (eval/reports/session-132/rrr/probes/p28_seeded_known_good.out: a known-worse that satisfies the rule reads NO READING; seedable worlds PASS; an unseedable world and an unreachable floor FAIL), never on real labels before the tag. Pre-tag the field remains the proxy: R3.7 forbids reading any Rev 3 rule on real labels before the tag, so R-COUNT's own C3 cannot be shown on real data now. The cited lines are R-POOL's published Rev 2 reading of the frozen session-115 labels — the SAME _rule function R-COUNT is read through (direction, worse-set, en/ru class chain, known-worse discrimination, readability), but NOT R-COUNT's own terms (DISPLACED class, the U.fusedN known-worse, its strata scope, A1-A3, the movable minimum). The probe p10 RE-READS a stored JSON after a sha256 check and EXECUTES NO READER CODE, so this round's reader change is not exercised by the proxy at all — the live checks above are what exercise it, on the real labels, after the tag)
  KNOWN-GOOD PASSES: R-POOL's treatment through the shared rule reads flip-recommended with its known-worse failing (input sha256 checked against lane L-PR3's identity record)
    EVIDENCE: eval/reports/session-132/rrr/probes/p10_c3_real.out#[bridged] KNOWN-GOOD R-POOL U12_vs_T10
  KNOWN-BAD FAILS: the shuffled known-worse selection put through the same terms fails the rule
    EVIDENCE: eval/reports/session-132/rrr/probes/p10_c3_real.out#[bridged] KNOWN-BAD R-POOL KW_Ushuf12_vs_T10
C4 REPEATABILITY
  (SCOPED BY OWNER RULING R-132-11 (eval/reports/session-132/owner-rulings.txt), an exception to R-129-13 C4 for THIS card only: the registered known-worse is the INDEPENDENT-rater-error world; shared (same-model) mistakes are a stated residual; the R-COUNT reading is relayed CONDITIONAL on that residual (R3.9 ledger (i)). Shown under independent rater errors; NOT shown for a systematic over-call. The CALIBRATED simulation (`eval/reports/session-133/simf/sim_rcount_r3.py` — the session-132 sim with its synthetic stratum taken from `r_count_strata`, every member, by question index; Fable r6 MAJOR-1) runs the FULL R-COUNT rule THROUGH the reader with A1-A3, r_count_n_movable_min and R-132-12's two live checks LIVE from this params block (round 4: no row's verdicts moved when the checks went live; session 133: re-run on THESE bytes, params block sha256 55674882…, every row byte-identical to the session-132 record of the 7e2fd2d8 params block): arm U's eligible counts drawn from the real capture, 85 candidates, T10 sharing U's scores; n 124 governed questions; the known-better world gives half the MOVABLE questions one relevant unit past the 12th (g 0.5 — a MODELLING CHOICE, not scaled from any measured figure; g 0.3 reads 0.907 and is the stated sensitivity, ledger (iii)); fp 0.03 is the TOP of an ASSUMED sweep, fn 0.03; P(same verdict) = sum p_v^2, a fresh world and fresh rater noise per replicate; UNREADABLE counts as different)
  P_SAME_KNOWN_BETTER: 1.000
    EVIDENCE: eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out#C4 n 124 (P1 64 P2 31 P3 29) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 400 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 15 n_movable None t10_rel 0.0 known-better
  P_SAME_KNOWN_WORSE: 1.000
    EVIDENCE: eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out#C4 n 124 (P1 64 P2 31 P3 29) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 400 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 15 n_movable None t10_rel 0.0 known-worse
  NOT SHOWN (residual, registered): with the second blind grade repeating the first in half the cases (rho 0.5) the known-worse world false-flips 19 of 400 (p_same 0.910) at fp 0.014 and 277 of 400 (p_same 0.574) at fp 0.03; no instrument in this design bounds rho — A1's disagreement share cannot (a low share is ambiguous between a low fp and a high rho; Fable r2 probe) — so the card claims nothing at rho > 0 (rows RESIDUAL of eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out, cited in prose; byte-identical to the session-132 record)
  RERUN: an executed re-run of 40 real rater calls (the session-114 blind re-grade lane) flipped 0 binary grades, so the folded labels — and every verdict computed from them — are unchanged by the re-run; the W9-F round's A1 lane re-runs EVERY grade >= 2 pair entering the pack, pass-1 records and pass-2 additions alike (R3.9 A1, session 133)
    EVIDENCE: eval/reports/session-114/lanes/en/round/regrade-reading.json#"binary_flips": 0,
  DETERMINISTIC SCORING: the reader is byte-identical on frozen inputs and the calibrated grid, seeded, reproduces byte for byte on a second run (re-run on THESE bytes, session 133 lane SIMF; every row of that grid is byte-identical to the session-132 record)
    EVIDENCE: eval/reports/session-116/lanes/pr3/identity/identity_rev2.out#cmp_vs_base_reader_bridged rc=0
    EVIDENCE: eval/reports/session-133/simf/determinism_r3-w9f.out#W9F-GRID-REPEAT cmp_rc=0
    EVIDENCE: eval/reports/session-133/simf/refill_compare.out#GRID-REFILL cmp_rows_rc=0
STAGING
  ZERO-COST: C0-C2 (and every C3 / C4 artefact) ran on frozen or generated data with zero model calls and no km write
    EVIDENCE: eval/reports/session-133/simf/p14_staging_zero_cost.out#ZERO-COST PASS
END TEST CARD

## OWNER SUMMARY — Rev 3 draft (plain language; nothing flips on this text)

**Where Rev 3 is read.** Nowhere on today's labels. The OI-341 re-pool, re-label and full draw run at Wave 9 step W9-10 item 8
on the fresh store (owner ruling R-116-5, recorded on main at f8ad888a6; controller note to lane L-PR3; runbook docs/runbooks/wave-9-opening-act.md:270). Every
Rev 3 rule is read there, once, after the tag. Every Rev 2 reading already taken (session 115: R-LLMK KEEP-NO-EVIDENCE, R-POOL
flip-recommended and flipped, R-COUNT and R-SEL UNREADABLE) stands as read. Rev 3 was written AFTER those readings were relayed,
so it is not blind to them; a fresh store is what makes its first reading out of sample.

**1. The passage-count rule (R-COUNT) could never be read (OI-534).** Its safety check (a "known-worse" arm that must lose) mixed
the old pilot questions with the en/ru round. On 4 pilot questions the passages that arm picks were never labelled, so the whole
rule read UNREADABLE, even though the en/ru half was fully labelled. Rev 3 reads R-COUNT only on the stratum that was labelled
for it (`r_count_strata`). A new check (item 2) shows this with no labels at all: under Rev 2's rules it finds the 4 unlabelled
pilot questions and refuses; under Rev 3 it finds none on the governed stratum. `rerank_keep_top` stays 12 until R-COUNT is read.

**2. "Keep with evidence" for the keyword leg was out of reach before any label was read (OI-536), and a new pin-time check
catches that class.** Rev 2 only counted a harm check as real where a "random words" copy of the leg (KWRandX@5) did measurable
harm. On the en/ru round that copy picked the same 12 passages as the baseline on every English-question cell (same:P1 and
cross:P1). So it could never register harm there, however the passages were graded, and the best a harmless leg could get was
KEEP-NO-EVIDENCE. New tool `eval/tools/oi341x_pincheck.py` works out, before any label is read, whether each rule's positive
outcome is reachable at all. It reads only the captures and the pool lists, never the grades. It exits 2 when a gated rule is
unreachable, and the controller then does not tag; it also flags floors that sit one question under their ceiling (the PREREG-kq
"floor 10 under ceiling 11" case). **Owner ruling R-116-12 (D-PR3-1):** the near-miss leg KNear@5 (the keyword slot filled with
near-miss passages instead of keyword hits, on the SAME pre-flip pool as T10; already captured and pooled) is the second harm check. It moves passages in all four cells, so a harm
line is readable wherever it can register a loss, and it keeps Rev 2's meaning ("a bad keyword leg can lose here"). It is thin:
three of the four cells rest on one movable question. A random 12-passage pick from the union pool (U.ushuf12) is printed beside
it, report-only. Without the KNear check, the pin-time check refuses Rev 3 on today's inputs.

**3. The keyword leg's baseline is re-described (no rule change).** R-LLMK compares the leg against T10, the pool as it was
before the R-POOL flip. Since session 115 production runs the union pool, so T10 is no longer what ships. The comparison still
measures the leg on its own (R-112-5), but not in the exact production setting. Rev 3 says so plainly and keeps the
production-shaped line (leg on the union pool vs the union pool) as report-only. **Owner ruling R-116-13 (D-PR3-2):** T10 stays
the base. Said plainly: a REVERT of the shipped leg rests on losses measured on the pre-flip pool, and a loss in the
production-shaped rows gates nothing.

**4. A production-shaped R-POOL line, report-only.** R-POOL was measured with the old keyword arm in the pool's keyword slot. Rev 3
adds the line production actually runs (union pool + shipped leg vs old pool + shipped leg, by priority class, with a shuffled
known-worse) as a printed, report-only row. The flip is done and nothing gates on this row.

## Rev 3 — session 116 amendments (DRAFT; lane L-PR3, branch s116/pr3; Rev 2 governs until the Rev 3 tag)

> Rev 3 — 2026-09-30, session 116, drafted in lane L-PR3's worktree off main `f6fe25115`. Sources: OI-534 and OI-536
> (docs/plans/open-items.md); lane L-RD2's reading (`eval/reports/session-115/lanes/rd2/REPORT.txt` §3, §8 (4), §9 N-3) and its
> Fable reading review MINOR 1 (`eval/reports/session-115/reviews/lane-rd2-reading-fable-r1.txt`); the PREREG-kq reading review
> MINOR 1 (`eval/reports/session-115/reviews/kq-reading-fable-r1.txt`: floor 10 vs a movable ceiling of 11); the session-115
> handoff §7 trap 9 (`docs/progress/wave-8-session-115-handoff.md`); lane L-PF's PLAN (`eval/reports/session-115/lanes/pf/PLAN.txt`
> design defect 6 and ROW 4); owner rulings R-116-5 (main `f8ad888a6`), R-116-12 (main `b0cf73f71`) and R-116-13 (recorded
> 2026-09-30T11:38:39Z in the main checkout's `eval/reports/session-116/owner-rulings.txt`, not yet committed at main `24c018541`;
> the controller's records commit carries it). Where Rev 3 conflicts with
> Rev 2 / Rev 1 / Rev 0, **Rev 3 governs AFTER its tag**. §D.0 gains four keys, edited in place so the reader parses them. Every
> other line of Rev 2 is kept verbatim, including the R2.3 exclusion-set paragraph (`oi341x_twomap` checks it verbatim against the
> s113 tag). Trust label unchanged: **`fable-silver-real`**. Nothing here is a gate, a verdict or a `km.strata_gates` row.
> Evidence (lane L-PR3, `eval/reports/session-116/lanes/pr3/`, text-free, counts only): PLAN.txt, probes p01-p03, identity/,
> pincheck/, tdd/, REPORT.txt.

**R3.0 Venue and blindness.** The first Rev 3 reading is taken at W9-10 item 8 on the fresh store (R-116-5), after its captures
and pools exist and BEFORE any of its labels is read. The tag order there: capture, pool, then `oi341x_pincheck.py` on those
captures + pools with exit 0 and its output committed, then this PREREG tagged, then labels read. No Rev 3 rule is read on the
session-114/115 labels. Under this unpinned draft the reader REFUSES the en/ru stratum (`verify_prereg_pin`: the tag in the
status line does not resolve; probe `identity/draft_refuses.out`). Disclosure: every Rev 3 change was written after the Rev 2
en/ru readings were relayed. The changes REPAIR structure; none was chosen by its effect on a reading. The W9-10 labels are
the first ones they meet. The W9-10 reading needs the reader to load the fresh store's strata (today's loader knows `pilot` and
`enru` only). That is a code change reviewed before the tag, and `r_count_strata` names the W9-10 strata in the same fill.
**Session 133: BUILT and FILLED.** The loader reads the W9-F strata `w9f-enru` and `w9f-oi341` (lane RCB, `8375a9f44`;
`eval/tools/oi341x_fliprules.py:151@8375a9f44`), and the params block's `r_count_strata` names them (lane PRF). On lane RCB's
synthetic 2-arm W9-F captures the filled bytes give pincheck rc 2 at 14 movable and rc 0 at 15, while the unfilled bytes
counted 0 movable under the PRE-FOLD tools (`eval/reports/session-133/prf/probes/p01_fill_params.out`); the head tools REFUSE that
load instead — a governed stratum not loaded (lane RCF, `eval/reports/session-133/rcf/probes/prf_p01_rerun.out`).

**R3.1 R-COUNT is read on its governed strata (OI-534; key `r_count_strata`, filled value ["w9f-enru", "w9f-oi341"] — session 133, the W9-F fill; the draft value was ["enru"]).** §D.1's "readable" term
now runs over the questions of the strata `r_count_strata` names. R-COUNT's contrasts, its known-worse, `by_class`,
`by_stratum` and the en/ru cell are all computed over those questions. Every other stratum is counted under
`excluded_strata_report_only`, and its Rev 2 lines stay printable by a Rev 2 reading. The scope never hides a defect on a
governed stratum: an un-pooled known-worse selection there still reads UNREADABLE (reader test
`test_rev3_r_count_strata_never_hides_an_unjudged_governed_row`). A governed stratum is one whose pool was built from R-COUNT's
own selections (§C.5 design B). The PILOT stratum is not one: its fused tail was never pooled (§D.2 R-COUNT, as Rev 1 stated).
The reader is `eval/tools/oi341x_fliprules.py` (validation in `_check_rev3`, `eval/tools/oi341x_fliprules.py:279`). Absent the
key, R-COUNT reads every stratum, as in Rev 2. With the key, a load that misses any stratum it names is REFUSED by
both CLIs (reader and pincheck, `check_loaded_strata`, lane RCF, session 133), as is a load mixing a W9-F stratum with any other.

**R3.2 Reachability is checked at pin time (OI-536, the PREREG-kq floor-vs-ceiling class; handoff §7 trap 9).**
* **The check.** `eval/tools/oi341x_pincheck.py` is label-free: it has no pack argument, only captures, pool membership and
  need-groups. Per rule x governed stratum x priority class it computes `n`, `struct_unread` and `movable`:
  - `struct_unread`: questions unreadable whatever the grades — an arm missing, a cross-tau or cross-identity pair, or a
    selected chunk never pooled.
  - `movable`: questions whose two selections differ. This is the label-free ceiling on better + worse.
  For each GATED rule (R-POOL, R-COUNT, R-LLMK) it then marks the positive disposition REACHABLE or UNREACHABLE by named
  blockers:
  - a contrast with `struct_unread` > 0;
  - no P1 question in the en/ru cell;
  - a direction floor (`net_min_*` of every governed population) above its movable ceiling;
  - an R-LLMK known-worse with no kept question or `movable` 0 (net >= 1 impossible);
  - an R-POOL / R-COUNT known-worse with `movable` 0: it selects what its base selects everywhere, so it fails the rule
    vacuously (fill check r1 MINOR 3);
  - an R-LLMK harm line (cell, class) where neither the probe nor a sensitivity contrast has `movable` >= 1 with
    `struct_unread` 0 on its kept questions.
  A headroom of 0 or 1 is flagged `tight` (the PREREG-kq class). **Exit 2 = no tag.** R-SEL (report-only, R-114-1) and the
  production row are printed and never refuse.
* **A W9-F round gates the tag on R-COUNT ALONE (owner ruling R-132-8; session 133, lane RCB `8375a9f44`).** When any W9-F
  stratum is loaded, pincheck's gated set is ["R-COUNT"] (`gated_rules`, `eval/tools/oi341x_pincheck.py:387@8375a9f44`):
  R-POOL and R-LLMK are printed with their reachability and NEVER refuse — the 2-arm capture (U, T10) carries no d25 or LLMKX
  arm, so both would read unreachable on every W9-F round. A reading with no W9-F stratum keeps the three gated rules above.
  Pincheck and the reader REFUSE (exit 2) a load that leaves any `r_count_strata` stratum unloaded or puts a W9-F stratum
  beside the pilot / en/ru strata (`check_loaded_strata`, `eval/tools/oi341x_fliprules.py:2324@552af2db0`); on a W9-F
  reading the reader stamps R-POOL, R-LLMK and R-SEL `report_only_r132_8` (`eval/tools/oi341x_fliprules.py:2218@552af2db0`).
  R-COUNT also gets a blocker when the label-free capture's movable count (`is_movable` over `r_count_strata`, the reader's own
  function `n_movable_capture`) is below `r_count_n_movable_min` (`eval/tools/oi341x_pincheck.py:312@8375a9f44`), and its
  direction floors are A3's (`a3_floors`). Executed: lane RCB's probe p02 and this fill's p01 (2-arm W9-F synthetic captures on
  the filled bytes: 14 movable -> rc 2, 15 -> rc 0); the real pilot inputs gate all three rules under the TAGGED Rev 2 bytes
  and are refused under the filled bytes, which govern no pilot stratum (`eval/reports/session-133/rcf/probes/q01_real_pilot.out`).
* **What it cannot see.** Reachable is necessary, not sufficient: whether a reachable line REGISTERS a loss, and whether a question
  has any relevant unit, are grade readings. The check does not claim either.
* **On the frozen session-115 inputs** (`eval/reports/session-116/lanes/pr3/pincheck/`, by key):
  - Under the TAGGED Rev 2 params (`pincheck-rev2.json`, rc 2), `gated_unreachable` is ["R-COUNT", "R-LLMK"].
    R-COUNT: `KW_UfusedN_vs_U12` `unjudged` 4, all pilot. R-LLMK: harm lines same:P1 and cross:P1, where the probe
    KWRandX@5's `movable` is 0 of its kept 4 and 6.
  - Under this draft (`pincheck-rev3-draft.json`, rc 0), `tag_admissible` is true and `tight` is ["R-LLMK:same_cell"]: the
    same-cell `movable_ceiling` 3 sits over a floor of 2, headroom 1.
  - The draft minus `r_llmk_harm_sensitivity` (`pincheck-rev3-nosens.json`, rc 2) gives `gated_unreachable` ["R-LLMK"].
  The W9-10 captures get their own run before the tag (R3.0).
* **The harm sensitivity contrast (keys `r_llmk_harm_sensitivity` [["KNear@{N}", "head12"]] and
  `r_llmk_harm_sensitivity_report_only` [["U", "ushuf12"]] — OWNER RULING R-116-12).** A harm line (a same-cell worse-set term,
  a cross-cell harm term) is demonstrable where the harm probe KWRandX@5 registers worse >= 1 in that (cell, class) on
  all_judged, OR where KNear@5.head12 does against the base's head12, with the same D-10 exclusion.
  `harm_probe[...]["sensitivity"]` and `["demonstrable_by"]` name which one fired.
  **Meaning.** KNear@5 is a leg-shaped control: the keyword slot filled with T10's own fused list just past the cut
  (near-miss passages, not keyword hits) on the same pre-flip pool (`eval/tools/rp_arms_kw.py:124-133`). So "demonstrable" keeps Rev 2's sense: "a bad keyword leg can lose something here".
  **The report-only line.** U.ushuf12 is 12 passages sampled at random from the UNION pool's >= tau set
  (`eval/tools/rp_readings.py:99-101`). It is not a perturbation of T10.head12: its contrast crosses the pool lever, so a loss
  it registers may be a pool-change loss. It is printed under `["sensitivity_report_only"]` and NEVER counts toward
  `demonstrable` (reader test `test_a_report_only_sensitivity_is_printed_and_never_counted`).
  Revert triggers are never gated by any of them (reader test `test_rev3_sensitivity_never_gates_a_revert`). Absent the keys,
  the Rev 2 rule applies.

**R3.3 R-LLMK's base, restated after the R-POOL flip (lane L-PF design defect 6; no rule change).** Rev 2 §D.2 calls the base
"the SHIPPED `rrf_truncate` pool". Since the session-115 R-POOL flip that is no longer true, and T10 is the PRE-FLIP pool:
* T10 carries the `PRE_FLIP_KEYWORD` override (`eval/tools/rp_capture.py:260`: keyword slot "today", `pool_mode` rrf_truncate),
  registered as T10 with the image cap (`eval/tools/rp_capture.py:277`).
* The keyword-arm templates pin `PRE_FLIP_POOL` (`eval/tools/rp_arms_kw.py:34`).
* The shipped `pool_mode` is "union_quotas" (km.toml:3037); the shipped `keyword_mode` is "llm_terms" (km.toml:3021) (line numbers re-cited at session 132; the session-116 draft cited 2553 / 2545, since moved).
So LLMKX@5 vs T10 measures the leg on the pre-flip pool: the leg's own effect, independent of the pool lever (R-112-5), not the
production configuration. The production-shaped leg contrast is Rev 2's secondary U:LLMKX@5 vs U (report-only, unchanged). The
frozen s114 capture predates the explicit pin, and its T10 ran rrf_truncate because km.toml did then (lane L-PF PLAN Q1).
**OWNER RULING R-116-13 (D-PR3-2): T10 stays R-LLMK's base** (comparability with every Rev 2 line; R-112-5). Consequence,
stated plainly: R-LLMK's REVERT triggers rest on losses measured on the PRE-FLIP pool, and a REVERT would act on the shipped
leg, which runs on the union pool. A loss in the production-shaped rows (Rev 2's secondary U:LLMKX@5 vs U, and R3.4) gates
nothing. A union-based R-LLMK would need a U:KWRandX@N arm registered and pooled; the translated random-words control is the
one missing piece (U:KNear@N and U:KFLAT@N are captured).

**R3.4 A production-shaped R-POOL row, REPORT-ONLY (lane L-PF ROW 4; keys `r_pool_production_arm_template` "U:LLMKX@{N}" /
`r_pool_production_base_template` "LLMKX@{N}", N = `r_llmk_fixed_n`).** `rules["R-POOL"]["production_row_report_only"]` prints:
* PROD_vs_base = U:LLMKX@5.head12 vs LLMKX@5.head12, the union pool + the shipped leg vs the pre-flip pool + the same leg;
* its known-worse KW_prod_ushuf12_vs_base = U:LLMKX@5.ushuf12 vs LLMKX@5.head12.
Both are read on the en/ru stratum, on_pair and all_judged, by priority class P1 first. Two properties:
* map-invariant (no alignment population), so the R2.3 two-map diff stays clean;
* never entering R-POOL's `reading`, `why` or `terms` (reader test
  `test_production_row_is_printed_report_only_and_never_moves_the_reading`).
It is never a gate on the done flip. U:LLMKX@5's keyword quota is 5, production's is 20, and the two pools are identical except
where the leg falls open (lane L-PF p02 case E). Each reading states its fall-open count. The known-worse selection
U:LLMKX@N.ushuf12 is NOT in `read_selections`: at W9-10 it may read unreadable unless the controller adds it to the pool's
`--extra` reads (report-only either way).

**R3.5 Construct validity per changed criterion ((a) what moves it, (b) what else moves it, (c) its ceiling / floor from the
committed pincheck output, (d) the known-worse it separates).**
* **R-COUNT direction** (UheadN vs U12 and vs T10, net >= 2 all_judged / >= 1 on_pair, governed strata):
  - (a) relevant units brought into the selection by passages beyond the 12th (the count lever).
  - (b) in the vs-T10 contrast the pool change too; tau 0.50; pack composition; pool coverage; grades; translation copies
    (family_collapsed report-only).
  - (c) `pincheck-rev3-draft.json` `rules.R-COUNT.direction`: `movable_ceiling` 10 (vs U12) and 12 (vs T10) of 30;
    `headroom.all_judged` 8 and 10. The floor is the negated ceiling. The worse-set is vacuous on vs U12 (a superset), so the
    vs-T10 worse-set is load-bearing.
  - (d) the known-worse U.fusedN (same count, fused order, no reranker): struct_unread 0 and `movable` 26 on the governed
    stratum, so it is readable and can fail. Its separation is re-shown on the W9-10 labels. Rev 2's published en/ru-alone
    known-worse line is a Rev 2 figure (lane L-RD2 REPORT §3), not a Rev 3 reading.
* **R-COUNT readability scope:**
  - (a) whether the governed questions' known-worse selections were pooled.
  - (b) the pool design and the stratum tags.
  - (c) `struct_unread` per stratum (Rev 2 params: pilot 4; draft: 0 on enru).
  - (d) the Rev 2 params on the frozen inputs refuse and the draft admits. Reader fixtures: a pilot-only defect is scoped out;
    a governed defect still reads UNREADABLE.
* **R-LLMK harm-line demonstrability (R-116-12):**
  - (a) whether a leg-shaped bad intervention on the SAME pool (KNear@5) can lose a baseline-selected relevant unit in that
    (cell, class).
  - (b) KNear@5's own candidate choice (T10's fused ranks past the cut); 4-8 kept questions per cell; grades.
  - (c) `pincheck-rev3-draft.json` `rules.R-LLMK.harm_lines`:
    - probe KWRandX@5 `movable`: same:P1 0 of 4, same:P2 1 of 4, cross:P1 0 of 6, cross:P3 1 of 6;
    - KNear@5 `movable`: same:P1 2 of 7, same:P2 1 of 8, cross:P1 1 of 8, cross:P3 1 of 7. Thin: three cells rest on one
      question;
    - report-only U.ushuf12 `movable` 3 in each cell.
    Floor 0 worse.
  - (d) reader fixtures: a sensitivity arm equal to the base leaves KEEP-with-evidence unreachable, and a report-only contrast
    that registers a loss counts for nothing. The pincheck refuses the draft without the KNear line
    (`pincheck-rev3-nosens.json`). Whether KNear@5 registers a loss per cell is read at W9-10 only.
* **R-LLMK same-cell direction** (unchanged rule, newly flagged): `movable` 3 of 15 under a floor of 2, headroom 1, `tight`. At
  this size KEEP-with-evidence needs at least 2 of those 3 movable questions to be gains and none a loss, and the exact sign-flip null
  stays large. Read "no evidence" there as "too few movable questions", as the PREREG-kq reviewer read floor 10 vs ceiling 11.
* **The pin-time check itself:**
  - (a) the captures' selections and the pool membership against each rule's floors.
  - (b) the reader's selection code (it imports it), the arm registry, the stratum tags.
  - (c) a boolean per rule plus the ceilings above.
  - (d) it refuses the tagged Rev 2 params (2 gated rules), refuses the draft minus the option, and admits the draft. Synthetic
    fixtures refuse an un-pooled governed known-worse, a harm probe equal to the base, a floor above the movable ceiling,
    and a flip-rule known-worse that cannot move
    (`tests/unit/eval_tools/test_oi341x_pincheck.py`).
* **The production-shaped R-POOL row: REPORT-ONLY by construction.**
  - (a) union membership under the shipped leg.
  - (b) the quota 5 vs 20 on fall-open; tau; pack.
  - (c) `pincheck-rev3-draft.json` `rules.R-POOL-production-row`: PROD `movable` 9 of 30 (P1 5, P2 2, P3 2), known-worse
    `movable` 13.
  - (d) the shuffled known-worse. Lane L-PF p06 read it once, report-only, after the Rev 2 tag.
  It is not a criterion for anything.

**R3.6 Unchanged.**
* Every Rev 2 rule and key, including R-SEL (report-only; R-114-1's deferral venue now folds into Wave 9 per R-116-5).
* The two-map rule R2.3 and its verbatim exclusion set; `read_selections` (the pool the W9-10 round must cover is the same
  set).
* The reader under the TAGGED Rev 2 PREREG reproduces the session-115 readings byte for byte on the frozen inputs.
  `identity/identity_rev2.out`: `cmp` rc 0 on both maps against the branch-base reader. With the one worktree-root leaf
  normalised, the sha256 equals lane L-RD2's committed 96cd06cb…22f4 and e872a7db…5496.
* `oi341x_twomap compare` now verifies the R2.3 allow-list against the tag the two reader runs were PINNED to (their
  `prereg_pin.prereg_pinned_tag`; function `pin_tag`), never the hard-coded s113 constant. It refuses a missing tag, two
  different tags, or a tag that does not resolve (fill check r1 MINOR 5; test
  `test_the_allow_list_is_checked_against_the_tag_the_runs_were_pinned_to`).

**R3.7 Not computed (and not allowed before the Rev 3 tag):**
* any Rev 3 reading: R-COUNT's disposition, R-LLMK's with the KNear@5 sensitivity, the production row's values;
* any per-cell loss count of KNear@5 or U.ushuf12;
* any prediction of what W9-10 will read.
The Rev 2 figures quoted above are Rev 2's, as published.

**R3.8 Owner rulings (recorded; the draft carries them).**
* **R-116-12 (D-PR3-1, 2026-09-30T11:35:31Z, main `b0cf73f71`): "Near-miss kw (Rec.)".** KNear@5 is the R-LLMK
  harm-sensitivity check (`r_llmk_harm_sensitivity`), with U.ushuf12 printed report-only (`r_llmk_harm_sensitivity_report_only`).
  The option list the owner saw was the corrected one: fill check r1 MAJOR 1 found that the first draft's "no leg-shaped
  control exists" was false.
* **R-116-13 (D-PR3-2, 2026-09-30T11:38:39Z): "Keep old-pool base (Rec.)".** T10 stays R-LLMK's base; REVERT triggers rest on
  losses measured on the pre-flip pool; the production-shaped union-pool rows are report-only (R3.3).

**R3.9 (session 132, lane RRR, W9F-42; revised in round 2 after Fable r1 REDESIGN and in round 3 after Fable r2 and owner
ruling R-132-8, and in round 4 after Fable r3 and owner rulings R-132-11 / R-132-12) — THE TEST CARD, THE DECISIVENESS
FINDING, A1-A3 AND THE TWO LIVE CHECKS, BUILT INTO THE READER (DRAFT; every owner question is RULED — R-132-8, R-132-11,
R-132-12; nothing here is in force until the Rev 3 tag is cut).** The card at the head of this file (owner
ruling R-129-13) was added after R3.0-R3.8; the session-116 Fable fill check r1 read the bytes BEFORE it, so the fill check
MUST BE RE-DONE on these bytes before the tag. Evidence is text-free, counts only, under `eval/reports/session-132/rrr/`. No Rev 3
rule was read on any real label: C3 is the R-POOL proxy (below); C1 runs the TAGGED Rev 2 bytes on the pilot inputs; C4 is a
simulation calibrated to the LABEL-FREE real capture.

* **Scope of the card — RULED (owner ruling R-132-8, 2026-10-17, `eval/reports/session-132/owner-rulings.txt`; amends R3.8's
  R-116-12 / R-116-13 by citation for the W9-F reading).** At the W9-F OI-341 re-read only R-COUNT DECIDES; R-POOL (flipped,
  OI-500), R-LLMK and R-SEL (R-114-1) print REPORT-ONLY — the R-116-12 / R-116-13 R-LLMK checks are printed, not decided on, and
  the translation-duplicate-aware keyword evaluation owed since session 114 (R-114-3 (i)) is de-scoped with them. The capture
  runs the 2 arms R-COUNT reads, U and T10 (248 reranker calls).
* **The finding (the draft rule as written is NOT decisive).** A simulation of the WHOLE R-COUNT rule THROUGH the reader
  (`sim/sim_rcount_cal.py` calls `read_rules`), calibrated to the real session-114 capture (arm U's >= tau counts per question,
  10 of 30 questions MOVABLE, 85 candidates, T10 = the same reranker on a different pool; `probes/p25_capture_shape.out`): the
  known-worse world (no relevant unit past the 12th passage) reads flip-recommended in 20-96 % of replicates as the ASSUMED
  false-positive rate runs 0.005-0.03 (`sim/sim-rcount-cal-grid.out` rows DRAFT, n 30 and n 124), and up to 40 % of replicates
  read UNREADABLE (one question losing its only relevant unit). Cause, attributed (`probes/p12b_c1_attribution_cal.out`): every
  false flip owes its gains to a unit the rater marked relevant that is not; an absolute floor (net >= 2) is crossed by noise.
* **A1 — `r_second_grade_min: true`.** Every grade >= 2 judgment carries a blind `second_grade` (a fresh lane, the section B.4
  re-grade mechanism extended to all grade >= 2 pairs); the READER keeps the MIN of the two and REFUSES a grade >= 2 judgment
  without one (`eval/tools/oi341x_fliprules.py`, `apply_second_grade`). **Registered reading (round-1 MINOR-1):** the rater
  false-positive rate is UNMEASURED today — the s112 / s114 figures (2 of 30, 0 of 40) are disagreements on grade >= 2 pairs, and
  the all-endorsing pass 2 measures nothing (OI-521). A1's lane gives the first measurement: the share of first-rater grade >= 2
  pairs the blind second grade puts below 2, with its n, printed beside the reading — REPORT-ONLY (round 3, Fable r2 MAJOR-1):
  it is NOT a NO READING trigger, because it cannot detect the failure it would guard (a rho 0.5 round shows a disagreement
  share inside the independent-error range; a low share means a low fp OR a high rho). A missing, null or non-integer second
  grade REFUSES by name (round 3). **Coverage (session 133 controller decision, lane RCB risk R3):** A1 re-grades EVERY grade
  >= 2 judgment that enters the pack — the pass-1 records AND the pass-2 additions pass 3 keeps — because the reader refuses
  any grade >= 2 judgment without a `second_grade`, and the fold refuses before writing anything when a grade >= 2 survivor
  of either class lacks one (`stamp_second_grades`, `eval/tools/oi341_gold_fold.py:516`; census `missing_pass1` /
  `missing_additions`). PLAN-W9F43 S8 runs after pass 3 for that reason (its section 5 cost includes the additions).
* **A2 — `r_unanchored_exclude: true`.** A question with no grade >= 2 unit in a gated population (on_pair or all_judged) leaves
  every rule's population and is counted (`unanchored_excluded`), as Bar 1's re-keyed pack lists its `unanchored_queries`.
* **A3 — `r_count_floor_frac: 0.2`, over the MOVABLE questions (round-1 MAJOR-1).** n_movable = the governed questions whose arm
  U holds more than 12 passages >= tau (`is_movable`, the R-SEL `is_active` analogue at the count lever's boundary). R-COUNT's
  floors: all_judged max(net_min_all_judged, ceil(0.2 x n_movable)); on_pair max(net_min_on_pair, ceil(0.2 x n_movable / 2)) —
  ONE form, the reader's (`_count_floor_params`). 0.2 is a pre-registered CONVENTION — "at least one in five of the questions
  that CAN gain does gain" — not a measured noise floor; the owner RATIFIED it (R-132-11). It never lowers a pre-registered
  floor and touches no other rule (reader tests `tests/unit/eval_tools/test_oi341x_fliprules_r39.py`).
* **A1-A3 and the minimum are RULED (owner ruling R-132-11), with the scoped C4 exception (card C4 header).**
* **R-132-12's two live checks — `r_count_kw_must_fail: true`, `r_count_seeded_known_good: true` (round 4, BUILT).** After the
  tag, inside the same reader run: (1) when R-COUNT's built-in known-worse (KW_UfusedN_vs_U12) does not fail the rule the reading
  is NO READING (it read "keep 12" before); (2) `_seeded_check` builds the seeded copy with `eval/tools/oi341x_seed.py` — per
  governed MOVABLE question the deepest relevant unit (grade >= 2 after A1; on_pair first) inside U's top 12 moved, in every
  arm, to the slots just past the 12th, each arm's score sequence kept by slot and the wire (fusedN) untouched — and reads
  R-COUNT on it: PASS iff readable and every primary contrast holds direction + worse-set; FAIL -> NO READING. The copy's own
  known-worse is printed report-only. The seeding record is counts only (governed, governed_movable, seeded,
  movable_without_unit_in_head); `seeded` counts questions in which a chunk MOVED, not effective gains (a relevant refill from
  rank 13 nets zero for that question). The seeded read is skipped on a row already UNREADABLE (it cannot change the reading).
  LEDGER (Fable r4 MINOR-1): the seeded copy INHERITS the round's UheadN_vs_T10 worse questions, so on a round whose T10 head12
  holds relevant units U's headN lacks beyond the seeded gains, check (2) reads NO READING where no-flip was the verdict — by
  design (the instrument cannot show a gain there), and UNSIZED: the sim's T10 shares U's scores and cannot produce the case. Every override to UNREADABLE moves the label-derived verdict fields under `before_override`
  (Fable r3 code MINOR-1). Tests: `tests/unit/eval_tools/test_oi341x_fliprules_r39.py`; executed both ways on synthetic
  fixtures (`probes/p28_seeded_known_good.out`); never on real labels before the tag (R3.7).
* **`r_count_n_movable_min: 15` — the REGISTERED NO READING trigger (round 3, Fable r2 MAJOR-2).** With fewer than 15 movable
  governed questions in the LABEL-FREE capture (counted before A2, the same count pincheck reads) R-COUNT reads UNREADABLE and
  names the reason (reader, `read_rules`; A3's floors keep the post-A2 count); pincheck compares the capture's movable count
  with it before the tag and exits 2 below it (BUILT session 133, lane RCB `8375a9f44`; R3.2). A CONSERVATIVE CONVENTION read off the grid's SIZING rows
  (minimum switched off, fixed movable counts, n = 3 x movable): at 2,000 replicates (rows SIZING2000) 13 movable reads p_same
  0.957 / 0.966 (known-better at fp 0.014 / 0.03), 14 reads 0.969 / 0.979, 15 reads 0.989 / 0.991 and 16 0.973 / 0.966; at 400
  replicates every larger count tested (18, 20, 25, 30, 41) clears 0.95 and 12, 10, 8, 5 do not. The 400-replicate 0.947 at 13
  was boundary noise; 15 sits above it with margin; from 15 movable up every SIZING / SIZING2000 known-worse row reads p_same >= 0.998 (15: 400 of 400 and 2,000 of 2,000 no-flip at both fp; 16 at fp 0.03 false-flips 2 of 2,000; 18-41: 400 of 400), while below 15 the known-worse world false-flips in four 400-replicate rows (5, 8, 10 and 12 movable) and in 3 of 2,000 at 14 (grid lines by key: `eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out#SIZING2000 n 42 (P1 21 P2 10 P3 11) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 14 t10_rel 0.0 known-worse`, `#SIZING2000 n 45 (P1 23 P2 11 P3 11) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 15 t10_rel 0.0 known-worse`, `#SIZING2000 n 48 (P1 24 P2 12 P3 12) fp 0.03 fn 0.03 g_movable 0.5 rho 0.0 reps 2000 design prereg A1 True A2 True A3_floor_frac 0.2 n_movable_min 1 n_movable 16 t10_rel 0.0 known-worse`); the registered 15 and its basis stand (corrected round 5: the round-4 'no SIZING row false-flips' was FALSE, Fable r4 MAJOR-1). The MOVABLE rows show the
  trigger firing at 13 and not at 15. It needs
  `r_count_floor_frac` (refused alone).
* **With A1-A3 live in the reader** (grid rows AMENDED): at n 124 governed questions, independent rater errors, P(same verdict)
  1.000 in both the known-better world (half of the movable questions gain one relevant unit past the 12th) and the known-worse
  world, at every fp 0.005-0.03 — the card's C4 cites the round-3 fp 0.03 rows (`eval/reports/session-133/simf/sim-rcount-r3-grid-w9f.out` rows C4, the
  minimum live). At n 30 it is NOT decisive (known-better 0.883-0.923),
  so the governed size must be the plan's 124 (C2). F-SWEEP rows: 0.1 and 0.3 are decisive under independent errors too.
* **Residuals, stated (imperfection ledger).** (i) A SYSTEMATIC Fable over-call (the second blind grade repeating the first,
  rho 0.5) is read as a gain: at n 124 the known-worse world false-flips 7 % at fp 0.014 and 69 % at fp 0.03 (F 0.3: 17 % at
  fp 0.03). That is the silver construct, not noise A1 can remove: R-COUNT reads "more passages bring more units Fable judges
  relevant, twice and blind", never human relevance (trust label `fable-silver-real` unchanged). NO INSTRUMENT in this design
  bounds it (round 3): A1's disagreement share cannot (above); a seeded known-false canary set measures the false-call rate on
  CLEAR negatives, not the shared over-call on borderline ones; a second grade by a different rater configuration is a design
  change not built here. So R-COUNT's reading is REGISTERED AS CONDITIONAL ON INDEPENDENT RATER ERRORS, the card's C4 is NOT
  SHOWN for rho > 0, and the relay states both (round-3 rows RESIDUAL: 19 / 277 of 400 false flips at fp 0.014 / 0.03; a
  stricter F 0.34 cuts the fp 0.03 case to 20 of 400 but finds a g 0.3 gain only 0.265 of the time, rows F034 — the option (C) the owner did not choose, R-132-11). (ii) Pool DEPTH decides the
  verdict: only movable questions can gain, so a round whose captures hold fewer than r_count_n_movable_min (15) movable
  questions is under-powered — it reads NO READING (above). (iii) A true effect at 0.3 of the
  movable questions (near the 0.2 bar) is not decisive (P(correct) 0.73-0.92; round-3 row G03 0.907): relayed as unresolved,
  never as a FAIL of the lever; g 0.5 itself is a modelling choice, not scaled from a measured figure. (iv) The world is
  synthetic: rank-independent relevance in U's top 12, one added unit per gaining question, T10's pool sharing 85 % of U's AND
  HOLDING NO RELEVANT UNIT OF ITS OWN — OPTIMISTIC for the known-better (a real T10 holding units U lacks fills the vs-T10
  worse-set and can turn a true gain into no-flip); one round-3 row gives T10 its own relevant unit in 10 % of questions and
  stays decisive (row T10REL, 1.000 / 1.000), a larger share is unmeasured; full pool coverage (the real round's coverage is pincheck's job, R3.2); U.fusedN's tail drawn from U's
  own 85 candidates. (v) The round-1 grid (`sim/sim-rcount-grid.out`, uniform 13-40 eligible counts, A1-A3 modelled outside
  the reader) is SUPERSEDED: its every-question-movable world made A3 look decisive where it is not (Fable r1 MAJOR-1).
* **Owed before the tag (session 133: four of the round-4 items DISCHARGED by lane RCB, `8375a9f44` + `60abc5832`; struck):**
  ~~the W9-F strata loader (R3.0)~~, ~~the fold carrying `second_grade` into the pack (A1's input; `--second-grade`)~~,
  ~~pincheck reading A3's floors, printing R-COUNT's movable count (`is_movable` — never pincheck's own "movable" line, a
  different class)~~ and ~~comparing it with r_count_n_movable_min (exit 2 below)~~ — lane RCB's probe outputs under
  `eval/reports/session-133/rcb/probes/` (p02: 14 movable rc 2, 15 rc 0; fold with / without `--second-grade`; p01 and p03:
  every Rev 2 path unchanged) and the filled params (`r_count_strata`, R3.1; `eval/reports/session-133/prf/probes/`). STILL
  OWED: the Fable fill check on these bytes (with `--require-review` on its tracked review file), then the W9-F captures,
  pool and pincheck exit 0 (R3.0), then the tag.

## Rev 2 — session 114 amendments (before any en/ru label is read)

> Rev 2 — 2026-09-29/30, session 114, drafted in the main checkout at main `bb4651e3c` (the s114/rd merge; `f58ecee91`
> adds the CLOSE-PLAN and one CONTROLLER-ACTIONS line). Sources: the owner rulings R-114-1..R-114-11 (`eval/reports/session-114/owner-rulings.txt`);
> SESSION-PLAN §1 step 2 and §5 fold map (`eval/reports/session-114/SESSION-PLAN.txt`); lane L-RD's reader and its PREREG
> text drafts (`eval/reports/session-114/lanes/rd/REPORT.txt` §6, §12, §13, §14 incl. round 5b — §14 GOVERNS); lane L-TX's
> two-map text AS REWRITTEN after its Fable r4 fold (`eval/reports/session-114/lanes/tx/REPORT.txt` §14); the D-7 disposition
> (`eval/reports/session-114/d7/DISPOSITION.txt`). Where Rev 2 conflicts with Rev 1 (§A-§D below) or Rev 0 (§R0), **Rev 2
> governs**; §D.0-§D.2 are edited in place so the reader (`eval/tools/oi341x_fliprules.py`, main `a6cb3bb78`) parses them.
> Trust label unchanged: **`fable-silver-real`**; nothing here is a gate, a verdict or a `km.strata_gates` row.

**R2.1 Priority classes (R-114-5, refined by R-114-6, R-114-8, R-114-9).** Every rule reads and prints its contrasts BY
PRIORITY CLASS of the (question language -> evidence language) pair, **P1 first**:

* **P1 (highest)** — an English question -> English evidence (en-en, R-114-8) or first-class non-English evidence (en-ru,
  en-zh, en-es; the retrieval first-class set of R-110-4; fa joins when added — a one-line CODE change to
  `P1_EVIDENCE_LANGUAGES` plus a test, never a PREREG-only edit).
* **P2 (moderate)** — an English question -> any OTHER evidence: non-first-class languages (e.g. en-de) and und / mixed
  evidence (R-114-9: "P2 as recorded"); AND a non-English question -> non-English evidence (ru-ru, zh-zh, es-es, zh-ru ...).
* **P3 (low)** — a non-English question -> English evidence (ru-en, zh-en, es-en).

Interpretation rule (pre-registered): a higher-class loss is NEVER offset by a lower-class gain. The en/ru cell term is the
CLASS CHAIN per population — P1 net >= 0 AND P1+P2 net >= 0; the pooled net (P1+P2+P3) is printed REPORT-ONLY. The pair ->
class map is the `priority_classes` params key (§D.0); the reader REFUSES a class that disagrees with its code-closed
derivation (`derive_priority_class`) and a capture pair that has no class (a new pair must be pre-registered first). A
question's class is keyed on its AUTHORED `pair`, never the detected query language.

**R2.2 R-LLMK is a KEEP / REVERT reading of a LIVE lever (R-114-4; the arm per R-114-7).** The owner turned
`keyword_mode = "llm_terms"` ON ahead of evidence (R-114-4) and ruled the TRANSLATED keywords part of the shipped design
(R-114-7: `keyword_languages` en/ru/zh/es, `keyword_llm_translate` true). So:

* the arm is the TRANSLATED leg **LLMKX@{N}** at the fixed **N = 5** (`r_llmk_fixed_n` 5 — the flipped value; the pilot
  argmax over `r_llmk_grid` is printed REPORT-ONLY); the base stays **T10** (the pre-flip keyword arm; rp_capture's T / T10
  carry an explicit `keyword_mode "today"` arm override, `PRE_FLIP_KEYWORD`);
* known-worse arms **KNear@5, KWRandX@5, KFLAT@5** (KWRandX = the TRANSLATED random-words control: L-KW's KWRand words plus
  their translations, through the same tiered statement and guard as LLMKX); harm probe **KWRandX@5**; the secondary
  `U:LLMKX@5` vs U line is REPORT-ONLY;
* the reading's outcomes are **REVERT-recommended / KEEP-with-evidence / KEEP-NO-EVIDENCE** (§D.2), never
  "flip-recommended" / "no-flip";
* **D-10 (fall-open controls, L-RD §14):** a question is EXCLUDED from a known-worse or harm-probe contrast when EITHER arm of
  that contrast carries a RECORDED fall-open flag (`keyword_llm_fallback:<kind>:` on the capture row's `flags`; kind =
  `fall_open_kind` of the arm name — llmkx, kwrandx, kflat ...), or when the control arm is ABSENT on that question; the
  excluded ids are NAMED per side (`control_excluded_questions[...]["fall_open"]["lever"|"control"]`, `["absent"]`). A
  control whose pool equals the base's but carries NO flag RAN and found nothing: it stays IN (`equals_base_report_only` is a
  census only). The PRIMARY contrast keeps the lever's own fall-opens (production falls open the same way;
  `lever_fall_open_ids` is REPORT-ONLY). With no question left a control contrast reads UNREADABLE (`no_control_question`,
  or `control_absent_from_capture`) and disposes to KEEP-NO-EVIDENCE unless a revert trigger fires. The capture fact the
  controller checks the exclusion against: L-EN's capture check reads `flags_by_kind` {keyword_llm_fallback:kwrandx: 10}
  and `kw_plugin_fallbacks` llmkx None x 30 (`eval/reports/session-114/lanes/en/REPORT.txt`, probe
  `probes/p09_capture_check.out`) — the reader's `control_excluded_questions["KW_KWRandX@5"]["fall_open"]["control"]` must
  list exactly those flagged ids; a mismatch is an instrument defect, recorded before any disposition is relayed. For the
  harm probe the exclusion is named under `harm_probe["<cell>:<cls>"]["excluded"]` (fill check NIT 1; its
  `questions_read` is the read coverage);
* **expected read coverage, PRE-REGISTERED (fill check NIT 2)** — derived from TEXT-FREE files only, never from labels: the
  fall-open ids are the `flagged` keys of `eval/reports/session-114/lanes/en/probes/capture-supp-report.json` (10, each
  `keyword_llm_fallback:kwrandx:StatementTimeout`), their pairs from the session-113 draw's
  `eval/reports/session-113/lanes/pkd/enru/draw/query-index.jsonl` (`pair` by `qid`): en-en ret-2001 / 2005 / 2013; ru-en
  ret-2012; ru-ru ret-2021 / 2023 / 2029 / 2031; en-ru ret-2028 / 2030. With the round's 30 questions by pair (en-ru 8,
  ru-ru 8, en-en 7, ru-en 7 — CONTROLLER-ACTIONS ~00:05, `questions` 30 in `capture-full-report.json`) and no LLMKX
  fall-open (`kw_plugin_fallbacks` llmkx None x 30), the expected harm-probe `questions_read` is same:P1 4, same:P2 4,
  cross:P1 6, cross:P3 6. `n_read` = `compare()['n']`, the questions readable on BOTH arms after the D-10 exclusion (an
  unjudged selected chunk, or a population with no relevant unit, makes a question unreadable and it is listed under the
  contrast's `unreadable`); the ADMITTED counts are 20 (KWRandX@5) / 30 (KNear@5) / 30 (KFLAT@5), and `n_read` equals
  them only where no such question exists. KNear has no fall-open path; KFLAT can write the flag but recorded none on
  this capture (p09 `kflat:None` x 30). A reading whose coverage differs is checked against these files before it is
  relayed;
* **`beats_coverage`** is printed per known-worse — `n_read` per population beside `lever_fall_open_n` and
  `enru_questions` — so a strike's read coverage is visible (L-RD §14 round 5b).

**R2.3 The family_collapsed population — REQUIRED for R-LLMK, at alignment level 0.80, under the TWO-MAP agreement rule.**

* **Map and level.** `r_llmk_family_collapsed: "required"`: an R-LLMK reading without `--alignment-map` REFUSES. The
  alignment maps are generated by `eval/tools/rp_family.py align-map` (main `30138d378`) at `--align-cos 0.80`
  (`ALIGN_COS` 0.80; D-7 disposition: lenient agreement `threshold_sweep` 0.80 = 0.9355 vs 0.75 = 0.871, `agreement_075` fn
  0 / fp 4, `eval/reports/session-114/d7/DISPOSITION.txt`) over the committed document-level family map
  `eval/packs/retrieval-silver/family-map-v1.1.json` (main `98bf66e5f`, sha256
  `9a494781989efd6b557ba772a2171da6f79c9fc5fae5983f876a72661932358d`). The en/ru maps are built from the FOLD pack (grade >= 2
  judgments), so they exist only after this tag; their level and both modes are fixed HERE. A 0.75 sensitivity line may be
  printed beside the reading (REPORT-ONLY).
* **Grouping (fine atoms).** A relevant unit joins the group of every map row of its document that shares ANY character with
  its span (half-open intervals); a unit overlapping rows of two or more groups REFUSES; an unmapped unit is its own group; a
  group of >= 2 rows all in one document refuses as unbridged (`_check_bridged`). So a unit an arm adds is a gain unless the
  baseline hit an ALIGNED copy of that same passage, and a passage split across chunks, or judged twice, counts once.
* **The TWO maps (D-7 round 2 v2: the bridging edges were copies on only 3 of 6 — by_stratum BR yes 1 / partly 2 / no 3,
  `eval/reports/session-114/d7/DISPOSITION.txt` — so neither map is privileged a priori).** (i) BRIDGED — two atoms of one
  document share a group only via a COMMON foreign atom aligned >= 0.80 to both; (ii) NO-BRIDGE (`align-map --no-bridge`) —
  atoms of one document never share a group. The reader takes ONE `--alignment-map`, so R-LLMK is read by **two runs of
  the reader with identical inputs except the map**. THE DIFF'S EXCLUSION SET (fill check MINOR 1) — these keys MAY differ
  between the two outputs: `alignment_map` (the map record: path / sha256 / rows / groups), `translation_family_treatment`,
  `grouping_census`; every value keyed by the population name `family_collapsed`, at any depth (the parenthetical is illustrative, not
  exhaustive: `by_class`, `class_chain`,
  `pooled_net_report_only`, `beats_known_worse`, `beats_coverage`, `contrasts`, and R-POOL / R-COUNT's report-only lines),
  and every aggregate computed over family_collapsed among other populations (the `terms` booleans such as `direction` /
  `worse_set_holds`, `struck_by_known_worse`, `same_harm_ok`, `cross_harm_ok`); `revert_triggers`,
  `revert_trigger_detail`, `revert_pending_alignment_labels`; and `reading`, `why`, `no_evidence_basis`,
  `unreadable_reasons`. EVERYTHING ELSE MUST BE IDENTICAL (params, `prereg_pin`, `questions`, `strata`,
  `r_llmk_selection_on_pilot`, `family_map`, every on_pair / all_judged / family_document_bound value,
  `control_excluded_questions`, `lever_fall_open_ids`, `harm_probe`, `secondary_report_only`); any other difference is an
  instrument defect and the reading is not relayed. No committed script compares the two outputs at this revision: a
  committed comparison script is a controller act OWED BEFORE the reading, applying exactly the rule below (L-TX's
  `read_family.py` computes the pilot's alignment-sensitive lists over rp_readings contrasts; it is not that script).
* **Alignment-sensitive questions.** A question is ALIGNMENT-SENSITIVE for a contrast when its better / worse / equal
  verdict under family_collapsed differs between the two runs; every such question is listed per contrast and class with
  both verdicts, and `all_judged` is printed beside every family reading. **Scope (fill check MINOR 2, controller
  decision):** the agreement condition DECIDES only on the PRIMARY contrast (LLMKX@5 vs T10 on the governed populations);
  alignment sensitivity on known-worse and harm-probe lines is printed REPORT-ONLY and never decides the disposition —
  known-worse map sensitivity never enters the labelled / pending-labels machinery, but a strike under EITHER map still
  blocks KEEP-with-evidence through the both-runs clause; the harm probe reads all_judged only and is map-invariant.
  A **LABELLED** sensitive question takes the verdict of the map its labels support: labelled COPIES -> the bridged map,
  labelled NON-COPIES -> the no-bridge map. **"Copy" (fill check MINOR 3, controller decision)** = a D-7 label of `yes`
  OR `partly` (the lenient D-7 agreement metric); `no` = a non-copy; a question whose moved units carry MIXED labels (copy
  and non-copy) stays PENDING. The label sets that count are the D-7 local-only label files named by sha256:
  `eval/reports/session-114/d7/local-only/labels.jsonl` `7c9bbff15ca3353c4433cdadb2d4f95c62d89332b786f465ac2264d28c4226cb`
  (round 1) and `eval/reports/session-114/d7/local-only/labels-r2v2.jsonl`
  `509f67593b41d77384292da3063e00d8349f670c73f449e38139a60c426d4469` (round 2 v2; the round-2 v1 labels are SUPERSEDED —
  their kit was voided), plus any FUTURE en/ru alignment labels committed by sha256 BEFORE the reading (shas from
  `eval/reports/session-114/d7/DISPOSITION.txt`). **No en/ru alignment carries a D-7 label today** (both D-7 kits were cut —
  CONTROLLER-ACTIONS ~17:45 and ~22:55 — before the en/ru fold existed, ~00:05): so on this round every alignment-sensitive question of the primary contrast is PENDING, and
  KEEP-with-evidence needs ZERO sensitive questions in the primary contrast. An **UNLABELLED** sensitive question is
  PENDING LABELS: only an unlabelled one counts as worse if it reads worse on EITHER map (a higher-class loss is never
  cleared by the map that hides it), and it counts as better only if it reads better on BOTH — the "better on both" clause
  governs the PRINTED nets only (fill check NIT 4); it never manufactures a KEEP. Every other rule term (direction,
  worse-set, en/ru cell, class chain) counts only where it holds under both maps.
* **The pending-alignment-labels rule.** A REVERT never rests on alignment-sensitive questions alone: where the
  family_collapsed REVERT trigger(s) would not fire with every UNLABELLED sensitive question read as equal, the disposition
  is REVERT-recommended PENDING ALIGNMENT LABELS — it stands only after those questions' moved units are D-7-labelled and
  the verdicts re-taken. Independently, the reader's own `revert_pending_alignment_labels` (a P1 or P1+P2 trigger resting
  on ONE question under family_collapsed alone, no trigger in on_pair / all_judged) names the qid and the text-free moved
  units (lost / arm_only, doc + span) to label; that reading also stands only after the labels. KEEP-with-evidence needs
  BOTH runs to read KEEP-with-evidence with no pending question in the primary contrast.
* **Elsewhere.** family_collapsed is REPORT-ONLY beside R-POOL and R-COUNT (SESSION-PLAN §5 F7). `family_document_bound`
  (`--family-map`, doc sha256 -> family id; a family's units merge only if no two share a document) is REPORT-ONLY
  everywhere and never a gate.

**R2.4 R-SEL is REPORT-ONLY (R-114-1).** `selection_mode` stays `"rerank_head"`; document_first is not read for a flip in
this round — the owner deferred its review to the Wave 10 opening with a purpose-built evaluation. R-SEL's contrasts are
still computed and printed (its selections stay in `read_selections`, so the pool is unchanged by this clause).

**R2.5 No combination rule with the keyword-need set (R-114-10).** The en/ru R-LLMK disposition and the keyword-need set's
own pre-registered reading (lane L-KQ; its own PREREG) are relayed to the owner SIDE BY SIDE, each with its own
disposition; the owner decides ("Decide after both"). Nothing here combines, weights or overrides one by the other.

**R2.6 Arm names RE-CONFIRMED against the merged registries on main.** Executed on main `bb4651e3c` (every template in
§D.0 formatted over `r_llmk_grid` [5, 10, 20, 40], each looked up in the union of `rp_arms_kw.arm_names()`,
`rp_arms_kw.arm_names("U:")`, `rp_arms_en.arm_names()` and rp_capture's built-in `register_arm` names): LLMKX@N, KNear@N,
KFLAT@N and U:LLMKX@N are registered by `eval/tools/rp_arms_kw.py` (last changed `1f297e7e3`); KWRandX@N by
`eval/tools/rp_arms_en.py` (added by the s114/en squash-merge `056e91e0b`); T10 and U by `eval/tools/rp_capture.py`
(`a6622cde0`, the T / T10 `PRE_FLIP_KEYWORD` override) — 20 of 20 template names and both bases found. This REPLACES Rev 1's
"CONFIRMED against L-KW's MERGED registry (main e678e52a8)" sentence. `r_llmk_base_arm` "T10" stays the controller's
decision (R-112-5).

**R2.7 `read_selections` changes, and the pool covers everything R-LLMK reads.** The R-114-7 templates change the selection
set (it formats every template over the whole grid, which F3 keeps un-narrowed): removed LLMK@N, KWRand@N and U:LLMK@N
head12; added LLMKX@N, KWRandX@N and U:LLMKX@N head12 (N in 5, 10, 20, 40). The en/ru pool was built BEFORE this edit from
the Rev 1 set PLUS L-EN's 31 `--extra` reads (`eval/reports/session-114/lanes/en/price/extra-reads.txt`: LLMKX@5/10/20/40,
U:LLMKX@5 and KWRandX@5 head12 among them). Every selection R-LLMK reads on the en/ru stratum (N = 5: LLMKX@5, KNear@5,
KWRandX@5, KFLAT@5, T10, and the report-only U:LLMKX@5 / U) is therefore POOLED. KWRandX@10/20/40 and U:LLMKX@10/20/40 are
NOT pooled on the en/ru round; they are never read there (the reading is at `r_llmk_fixed_n` only) and would read
UNREADABLE by absence, never as evidence. The pilot argmax table stays report-only (the pilot captures carry no KWRandX
arm, so its known-worse lines read unreadable-by-absence there).

**R2.8 Controller label-exposure record.** Before this tag, three things reached the controller transcript
(`eval/reports/session-114/CONTROLLER-ACTIONS.txt`): (i) the eight en/ru pass-1 labellers' hand-back messages carried grade
histograms and some grade >= 2 label ids / quotes (the ~21:50 LABEL EXPOSURE line); (ii) the L-EN fold's COUNTS (the ~00:05
line: 30 queries, 436 silver, 2 disputed, 30/30 anchored — en-ru 8, ru-ru 8, en-en 7, ru-en 7); (iii) lane L-KG's coverage
dry run read the en/ru gold to count coverage, output counts only (the ~03:00 line, `labelled_questions` 56). No fold
content and no reading was read by the controller, and **no amendment here was made in response to label content**: each
decision's time is logged in `eval/reports/session-114/CONTROLLER-ACTIONS.txt`.
BEFORE the exposure: R-114-5 priority classes (~13:40), R-114-6 (~13:50), the L-RD dispatch carrying `r_llmk_fixed_n` /
the live-lever dispositions / the family hook (~14:05), the en-en class question — open since L-EN's decision D-EN-1
(~14:50, en-en = P2 by controller pre-registration, owner told; SESSION-PLAN §5 F2) — the family population (~15:40), the
D-7 level 0.80 (~18:45), R-114-7's LLMKX arm (~21:25).
AFTER it: R-114-8 (en-en = P1) answered that ~14:50 question, and R-114-9 (und / mixed = P2) and R-114-10 (no combination
rule) are OWNER rulings recorded ~22:35 — owner acts on the class of a pair and on the relay, not controller amendments
(controller attestation, the ~03:45 line: no owner question referenced label content). The two-map rule originates in the
D-7 round-2 v2 disposition (~23:50, blind alignment labels on pilot-map kits) and was folded at ~00:15 / ~00:40; the D-10
fall-open rule at ~23:35 / ~00:25; the L-RD round-5 fold at ~02:00 (the lever's own fall-opens KEPT in the primary
contrast, `beats_coverage` printed) is a post-exposure instrument fold that is INERT on this round (LLMKX records no
fall-open, `kw_plugin_fallbacks` llmkx None x 30; `beats_coverage` is print-only). None of these folds read an en/ru
relevance label. Labeller dispatch texts since require a counts-only hand-back.
The '~HH:MM' labels in eval/reports/session-114/CONTROLLER-ACTIONS.txt after its 13:28 line are the controller's
estimates, not wall-clock times (the session ran ≈ 13:00-17:15Z by artefact timestamps, e.g.
merges/20-fix-b484e8ff6/rc.txt start 15:00:38Z); their ORDER is correct, and the pre-registration relies only on the order
(each decision logged before or after the exposure lines). This applies to every "~HH:MM" CONTROLLER-ACTIONS time cited
in this file (R2.2, R2.3, R2.8).

## Rev 1 — session 113 (history; Rev 2 governs where it amends)

> Rev 1 — 2026-09-29, session 113, lane L-PKD (OI-526; OI-511 en/ru; OI-520 / OI-521 / OI-522), from the lane PLAN rev 1.1
> (`eval/reports/session-113/lanes/pkd/PLAN.txt`) with the Fable plan review r1 folds 1-10 and the owner rulings R-113-5
> (D-1 = (a)) and R-113-6 (R-COUNT; D-5: the CONTROLLER pins). The pin is MECHANICAL: the line above sits in the first 20
> lines; until the annotated, pushed tag `s113-pin-oi341x-prereg` exists on the commit carrying this text,
> `km.evalx.runner.verify_prereg_pin` REFUSES this file, and `eval/tools/oi341x_fliprules.py` REFUSES to read any en/ru
> label (no unverified override exists for that stratum). Any edit after the tag un-pins it (`git diff --quiet <tag>`).
> ✅ PRE-TAG FILLS in §D.0 DONE (session 113 controller, from L-KW's merged registry + pilot reading): `r_llmk_grid` [5, 10, 20, 40]; the session-113 secondary arm "U:LLMK@{N}" is SUPERSEDED by Rev 2 ("U:LLMKX@{N}", R-114-7). The TAG `s113-pin-oi341x-prereg` is taken in session 114 after a Fable check of the fills and BEFORE any en/ru label is read (R-113-6).
> The arm names are RE-CONFIRMED in Rev 2 (R2.6) against the merged registries on main `bb4651e3c`: the R-114-7 templates
> `r_llmk_arm_template` LLMKX@{N}, `r_llmk_known_worse_templates` KNear/KWRandX/KFLAT@{N}, `r_llmk_harm_probe_template`
> KWRandX@{N}, secondary "U:LLMKX@{N}" on base "U" (eval/tools/rp_arms_kw.py, eval/tools/rp_arms_en.py,
> eval/tools/rp_capture.py); `r_llmk_base_arm` = "T10" is the controller's decision (R-112-5).
> Rev 0 (below, §R0) is kept verbatim as history; where §A-§D amend it, §A-§D govern. Trust label unchanged:
> **`fable-silver-real`**; nothing here is a gate, a verdict or a `km.strata_gates` row (D-IMPL-278 decision 1).

## §A. Rev 0 amendments owed by the pilot (OI-526; lane L-PKL REPORT §4 items 1-10, decisions C-1..C-6)

1. **The pilot population is 26 queries**, not the 30 of §2 (`eval/reports/session-111/pk-pilot/merge.json`
   `queries_written` 26; `need_units_dropped.need_refused` 3); 17 grading units (9 paired).
2. **Input identity (sha256):** labelling-pool `732c09093738018b46660c36dad73dbe7d7c396842c4633d1a035865e87edd37`,
   pool.jsonl `e112f645d1d1b585e8f7c92a01384e15c12018d4b2cce53fa459d40cf6852897`, grading-units `2093f3fc08a9…` (L-PKL §4),
   queries-pilot `431f530198b626d7f404bc960575706745cfe85d9c891416585b258be2daacaa`, need-groups-pilot
   `cd24111140bbe707a81e96d7816f7a587671ba7ff023fe6bbf571b6906523352`. `pool-manifest.json` `pool_sizes.mean` 63.46 (< 80:
   the §4 fallback did not fire). S_tr / S_kg entered through the D-RP-2 TOP-UP round (not the main pool): 355 top-up pairs
   (`eval/reports/session-112/pk-labels/rounds.json` `rounds.topup-1.pooled_pairs`), merged pool 1,767 pairs.
3. **Rubrics:** pass 1 `rubric-pass1-oi341x.md` `e2a964d10adebb4d416ec261a0fca9a2c21709322abb0df708053689f2176f12`;
   pass 2 / pass 3 are NOT "unchanged" (§5 of Rev 0 and line 4 of the pinned pass-1 rubric are stale since decision C-1):
   `rubric-pass2-oi341x.md` `a7ce4b425ba1ab32e763c582e89903ef236751055efaf2d25e1e3b9fd88861f2`, `rubric-pass3-oi341x.md`
   `ddd9e92626367111fc0c911b1db53da05559ecb4fb653bc4cdc7d4327bf96589`. The pass-1 rubric file is NOT edited (its sha is the
   instrument); the Rev 1 `defect` field (§B.3) is announced in the dispatch text.
4. **Shard rule (pilot):** seed 112, 8 pass-1 lanes round-robin, 12 canaries per shard, refuse below 6, catch floor 0.70; the
   canary-RESCUE lane 09 — its filler RAN at 24 (the runlines passed 24 although the tool default is 48, CONTROLLER-ACTIONS
   session 112 ~15:54; 10 of lane 09's 12 non-OK lines shared one reason string, ~15:59); top-up lanes numbered after it.
5. **Canaries are planted in PROPORTION** to each shard's feasible records, NOT stratified by chunk language (C-3); the
   census reports the per-language catch over the REALISED count. The pilot's catch 108/108 is REPORT-ONLY (OI-521): three
   main lanes (02, 04, 07) kept no genuine grade-3 record (lane L-PKD probe p03 part A), so a drop-every-grade-3 auditor was
   not separable there.
6. **Fold:** `--keep-off-pair --need-groups`, version `0.1.0-oi341x-pilot`, both registries (main + rescue); `fold` and
   `fold-merged` both kept.
7. **Scorer (row 4):** k 10; the ranking->source map of `eval/tools/oi341x_row4.py` `DEFAULT_RANKINGS`; relevant = grade >= 2;
   R7's excluded set {und, mixed, unlabelled, visual kind}; collapse rules `none` and `family_language` (C-5), per-query
   ceilings with every cell.
8. **Echo balancing is NOT available on the pilot** (every family-seeded pilot query is seeded from the non-en side; C-4).
9. **The (d)(ii) prediction:** translate-and-replace moves recall TOWARD its target language (`target_shift.shift` > 0),
   read against the pilot's paired SD — never a verdict.
10. **Tool identity:** the tools that produced the pilot fold are those at session-112's merged tree; every tool the en/ru
    round runs is fixed by the TAG commit (the pin fixes the whole tree, not one file).

## §B. Instrument changes for every NEW labelling round (OI-520, OI-521, OI-522)

1. **Scratch (OI-520):** every labeller — authoring and labelling — gets a FRESH directory minted by
   `eval/tools/oi341x_labelkit.py mint` (`os.mkdir`, mode 0700; the shard render written O_EXCL, never overwritten; a marker
   with the shard and render sha256; the registry on the orchestrator's path). `labelkit check` runs before every prepass and
   CONTENT-scans every file under the scratch root: a registered `label_id` outside the registered dirs (`FOREIGN_COPY` —
   any file name), another lane's ids inside a lane dir (`CROSS_LANE`), a changed render / marker, or a pool-defect report
   (`POOL_DEFECTS_EXPOSED`) -> exit 2. Residuals (stated): a DELIBERATE read of another dir on a shared filesystem is not
   preventable by the kit; authoring passes are checked for collisions and tampering, not for need-text copies; and a
   pass's check SKIPS the dirs minted for OTHER passes of the run root (they are those passes' homes — a re-grade shard
   legitimately carries pass-1 ids), so a copy placed inside another pass's dir is not seen by this pass's check.
2. **Survivors (OI-521):** pass-2 shards are cut with `oi341_shards.py pass2 --min-genuine-survivors 2 --stratify-grades`:
   the transplant pool is capped so at least min(2, genuine grade-3 count) genuine grade-3 records stay un-planted per shard,
   and grade >= 3 / grade 2 / the rest are dealt across lanes in that order. Simulated on the s112 labels (probe p03 part B):
   F0 (today) 3 lanes with 0 survivors; F1 / F2 every lane >= 2, every lane still realises 12 canaries. The census prints,
   per lane, `genuine_survivor_ok_rate` beside a SIMULATED drop-every-grade-3 auditor, or `separation: none` where a shard had
   no genuine grade-3 left (a 1.0 catch is then not read). Rescue filler 48.
3. **Pool defects (OI-522):** `oi341x_prepass.py pool-defects` FLAGS (never removes) candidates by the rules EMPTY /
   SHORT (< 40 alphanumerics) / HEADING (one line, <= 12 words, no sentence terminal) / MARKUP (> 0.40 non-alphanumeric)
   — thresholds fixed before their first reading (probe p04: HEADING precision 1.000 recall 0.671, union precision 0.676
   recall 0.835 against the 85 hand-listed s112 defects, 0 flags on a grade >= 2 record). The flags are ORCHESTRATOR-side
   only (the CLI refuses a lane input / scratch path; `labelkit check` refuses them under the scratch root). Pass-1 records
   MAY carry `defect` in {heading_only, empty, chrome, boilerplate, markup, refusal_text, ocr_garbage, other}; an unknown
   value is fatal (`BAD_DEFECT`).
4. **The blind re-grade (pass-2 disagreement check):** after prepass1, 40 pairs grade-stratified (10 per grade 0-3 where
   supply allows) from THIS round's pass-1 output, cut as ONE extra pass-1 shard for a FRESH lane number (the runline's
   default 20); `labelkit regrade` REFUSES a lane number that graded any of the SAMPLED originals (the check is
   sample-scoped: it compares the lane with the origin lanes of the pairs drawn), kept OUT of the fold. Read (`labelkit regrade-read`):
   relevance agreement with n, and `pass2_contested_catch` = of the pairs the re-grade flips, the share pass 2 flagged non-OK,
   with n. REPORT-ONLY: no floor is pinned (the s112 re-label had 2 binary disagreements in 30 — no floor is readable at
   that n).

## §C. THE EN/RU OUT-OF-SAMPLE STRATUM (OI-511 en/ru; fold r1-4: REQUIRED evidence for every flip in §D)

1. **Exclusions (by document sha256, per-file refusal if a file matches none):** X1 the OI-341 pack's seed documents
   (`eval/silver/retrieval-oi341/draw/subject-seeds.jsonl`, `…/topup-ru-en/draw/subject-seeds.jsonl`), X2 the session-111
   PK draw's seed documents, X3 every document carrying an OI-341 gold judgment (`eval/real/gold/retrieval/queries.jsonl`),
   X4 every document with a candidate in the pilot's labelling pools (session-111 `pool.jsonl` + session-112
   `merged-pool.jsonl`). Executed draw (`eval/reports/session-113/lanes/pkd/enru/draw/draw-manifest.json`):
   `exclusion_counts` seeds 211 / gold_docs 143 / pool_docs 326 / union 448 (unmatched keys: 4 + 1 in the two OI-341 seed
   files — documents today's store no longer holds), `documents_after_exclusion` 272.
2. **The draw:** `oi341x_draw.py --enru-oos`, seed 113, 8 EN seeds (en-en + the PAIRED ru-en) and 8 RU seeds (ru-ru + the
   PAIRED en-ru), one need unit per seed, doc cap 2, family cap 2, qids ret-2001.., need ids need-2001.. (the pilot's are
   need-0001..); `queries_by_pair` 8 / 8 / 8 / 8; two executions identical (`enru/determinism.txt` diff_rc 0).
3. **Authoring:** the pilot's two-step path — D-NEED (session-111 text) -> `check-needs` -> D-QUESTION-en (session-111) and
   D-QUESTION-ru (`eval/reports/session-113/lanes/pkd/dispatch/D-QUESTION-ru.txt`) from two different lanes -> `merge`
   (a unit missing either question is dropped WHOLE). Echo statistic report-only; no single-step control this round.
   Residual: the need glosses are English for RU seeds.
4. **The PREFIX rule:** units are taken IN DRAW ORDER per side; the round takes the first K surviving units per side
   (`oi341x_enru.py prefix`); K = the largest k in 5..8 whose DRY PRICE (`oi341x_enru.py price`: per grading unit the union of
   every READ selection's chunks) is <= 2,000 records (fold r1-10). If k = 5 does not fit, arms leave the pool in this PINNED
   order: the depth-150 arm, then KFLAT at non-selected N, then the T10-deeper arm (a controller act, recorded). A question the
   fold leaves unanchored is reported; the ">= 5 per pair" count is over ANCHORED questions; a shortfall is never refilled
   after labels.
5. **Pool — design B (controller decision D-2):** the union of every (arm, selection) the rules of §D read
   (`oi341x_fliprules.read_selections`) plus L-KW / L-DQ's own reads (`--extra`), from ONE frozen capture of the registered
   arms, joined READ ONLY through `oi341x_topup.py build` (skeleton units, round `enru-1`), in ONE labelling round. Design-B
   invariance was executed on the pilot (probe p07: same better/worse ids on 8 of 8 contrast x population lines); a
   selection that is NOT pooled reads UNREADABLE, never report-only. Headroom (c) is therefore read on the PILOT only.

## §D. THE PER-LEVER FLIP RULES (fold r1-7; R-112-5 each lever on its own evidence; R-113-1 cost report-only)

Reader: `eval/tools/oi341x_fliprules.py` — a RECOMMENDATION per rule with every term by key: R-POOL / R-COUNT
"flip-recommended" / "no-flip" / "UNREADABLE"; R-SEL the same, REPORT-ONLY (R-114-1); R-LLMK, a LIVE lever since R-114-4,
"REVERT-recommended" / "KEEP-with-evidence" / "KEEP-NO-EVIDENCE" (Rev 2 R2.2). Flips and reverts stay the controller's acts
(km.toml asserted + FULL gate + deploy + live check).

### §D.0 Parameters (the reader parses this block; a missing or malformed key refuses)

<!-- flip-rule-params -->
net_min_all_judged: 2
net_min_on_pair: 1
lever_class_worse_max: 1
r_sel_n_active_min: 8
r_llmk_base_arm: "T10"
r_llmk_arm_template: "LLMKX@{N}"
r_llmk_known_worse_templates: ["KNear@{N}", "KWRandX@{N}", "KFLAT@{N}"]
r_llmk_harm_probe_template: "KWRandX@{N}"
r_llmk_secondary_arm_template: "U:LLMKX@{N}"
r_llmk_secondary_base_arm: "U"
r_llmk_grid: [5, 10, 20, 40]
priority_classes: {"en-en": "P1", "en-ru": "P1", "en-zh": "P1", "en-es": "P1", "en-de": "P2", "en-und": "P2", "en-mixed": "P2", "ru-ru": "P2", "zh-zh": "P2", "es-es": "P2", "ru-en": "P3", "zh-en": "P3", "es-en": "P3"}
r_llmk_fixed_n: 5
r_llmk_family_collapsed: "required"
r_count_strata: ["w9f-enru", "w9f-oi341"]
r_llmk_harm_sensitivity: [["KNear@{N}", "head12"]]
r_llmk_harm_sensitivity_report_only: [["U", "ushuf12"]]
r_pool_production_arm_template: "U:LLMKX@{N}"
r_pool_production_base_template: "LLMKX@{N}"
r_second_grade_min: true
r_unanchored_exclude: true
r_count_floor_frac: 0.2
r_count_n_movable_min: 15
r_count_kw_must_fail: true
r_count_seeded_known_good: true
r_count_seeded_unjudged: "miss"
<!-- /flip-rule-params -->

`r_sel_n_active_min` 8 is a pre-registered CONVENTION (not a measured noise floor), like the 0.01 lit-marginal margin.
Rev 2 keys (R2.1-R2.3): `priority_classes` is the R-114-5/6/8/9 pair -> class map — P1 = an English question -> en / ru /
zh / es evidence; P2 = an English question -> any other evidence (non-first-class, und, mixed) and a non-English question
-> non-English evidence; P3 = a non-English question -> English evidence. It covers every authored pair of the pilot and
en/ru captures plus en-und / en-mixed (R-114-9, no draw mints them today); the reader refuses a class that disagrees with
`derive_priority_class` and a capture pair with no class. `r_llmk_fixed_n` 5 is the shipped N (R-114-4); the pilot argmax
is printed report-only. `r_llmk_family_collapsed` "required": R-LLMK reads family_collapsed as a governed population (a
reading without `--alignment-map` refuses), under the two-map rule of R2.3. `net_min_family_collapsed` is not set, so that
population's direction threshold is `net_min_all_judged` (2). The arm templates are the R-114-7 translated set (R2.6).
Rev 3 DRAFT keys (R3.1-R3.4; optional in the reader, absent = Rev 2): `r_count_strata` (R3.1), `r_llmk_harm_sensitivity`
/ `r_llmk_harm_sensitivity_report_only` (R3.2, owner ruling R-116-12), `r_pool_production_arm_template` / `r_pool_production_base_template` (R3.4, report-only).

### §D.0a Tau and rerank identity (branch review r2 MINOR 2; owner ruling R-113-9)

R-113-9 raised the shipped Qwen3 rerank tau from 0.10 to **0.50**. The tau a reading uses is WHATEVER THE CAPTURE'S
arm records say (each record carries `tau` and its rerank `identity`); the en/ru round is captured after R-113-9, so it
reads at **0.50**. **Every pilot figure quoted in this file** (R-POOL 4 / 1 / 21; R-SEL `n_active` 3; R-COUNT 4 / 0 / 22 and
6 / 0 / 20; the §B / §C pilot probes) **is at tau 0.10** — the session-112 capture. The reader REFUSES (UNREADABLE,
reason `cross-tau` / `cross-identity`) any contrast whose two arm records differ in tau or in rerank identity, so a 0.10
arm never meets a 0.50 arm inside one contrast; each rule also prints its contrasts per stratum (`by_stratum`) so the
0.10 pilot and the 0.50 round are read apart as well as pooled.
**What 0.50 means for document_first, plainly:** R-SEL reads only questions with MORE than 38 candidates scoring >= tau.
At 0.10 the pilot had 3 of 26 such questions; at 0.50 far fewer candidates clear the cutoff, so on this round R-SEL will
almost certainly read UNREADABLE (`n_active` < 8). That is not a "no" to document_first — it means this round cannot
measure it at all: with >= 0.50 passing, fewer than 38 passages usually qualify, so "one passage per document first"
and "the best-scored passages" select the same set. document_first stays OFF, and it is only measurable at a setting
where more than 38 passages clear the cutoff (a deeper pool at L-DQ's depth, or a lower tau).
**The pilot's T10 baseline for R-LLMK:** the s112 pilot capture holds T10 at 0.10; L-KW's extra PILOT capture
RE-CARRIES T10 at 0.50 beside its LLMK / KNear / KWRand / KFLAT arms and is listed LAST (`--pilot-llmk-capture`, merged
after the s112 captures, so its T10 record wins) — for R-LLMK's N selection only; R-POOL / R-SEL / R-COUNT keep the 0.10
pilot rows (merging the 0.50 T10 into them would make every pilot R-POOL question cross-tau).

### §D.1 Common terms (both populations all_judged and on_pair; field "exact"; the harness hit rule)

* **readable** — every contrast the rule reads (known-worse included) has no unreadable question and every named arm is in
  the capture; else UNREADABLE (for R-LLMK's known-worse and harm-probe contrasts, fall-open and absent questions are first
  excluded and named under Rev 2 R2.2's D-10 rule).
* **direction** — net = better − worse >= 2 (all_judged) and >= 1 (on_pair); the EXACT sign-flip null
  P(net >= threshold | k non-tied) is printed beside every reading. At the pilot's sizes that null is 0.19-0.38 (the
  reviewer's probe: k=5 0.188, k=10 0.377), so the direction clause alone is weak evidence: **the worse-set clause is
  load-bearing.**
* **worse-set** — every worse question is classified mechanically from the capture: LEFT_POOL (no covering chunk in the
  treatment's rerank pool), BELOW_TAU, DOC_ORDER (>= tau and inside the ceiling in rerank order, past it in the
  document-first admission order), DISPLACED (>= tau, outside the selection otherwise), plus NEWCOMER (the treatment's
  selection holds a chunk its baseline's pool did not). The rule's LEVER class may carry <= 1 worse question and fewer than
  `better`. Every worse id is listed with its class; the controller adds a one-line note per id (a note, never a term).
* **priority classes / en/ru** (Rev 2 R2.1) — every contrast is printed BY PRIORITY CLASS (`by_class`, P1 first). The en/ru
  cell (the questions of the en/ru STRATUM, stamped `enru` by the reader's loader; never selected by pair, so a pilot en-en
  question can never enter it) is read as a CLASS CHAIN per population: P1 net >= 0 AND P1+P2 net >= 0 (a higher-class loss
  is never offset by a lower-class gain — R-114-5/6). The pooled net (P1+P2+P3) is printed REPORT-ONLY. No P1 question
  (en -> en/ru/zh/es, R-114-8) in the cell -> UNREADABLE.
* **pair keying** — a question's class is keyed on the capture's AUTHORED `pair` (oi341x_draw: question language x
  seed-document language), never the detected `qlang`; a pair absent from `priority_classes` REFUSES until it is
  pre-registered.
* **family_collapsed** (R-114-4, lane rule 25; Rev 2 R2.3) — the all_judged units grouped by PASSAGE ALIGNMENT. The map:
  `--alignment-map`, lane L-TX's text-free JSONL `{doc_sha256, char_start, char_end, group}`, rows = the generator's FINE
  ATOMS (chunk-level spans in the judgments' canonical frame), built by `rp_family.py align-map` at 0.80 over
  `family-map-v1.1.json`. A unit joins the group of every row of its document that shares ANY character with its span
  (half-open intervals); a unit overlapping rows of two or more groups REFUSES; an unmapped unit is its own group; a group
  of >= 2 rows all in one document refuses as unbridged. REQUIRED third population for R-LLMK (threshold
  `net_min_family_collapsed`, default net_min_all_judged; a required reading without the map refuses), read on TWO maps
  (bridged and `--no-bridge`) under R2.3's agreement and pending-alignment-labels rules; REPORT-ONLY beside R-POOL /
  R-COUNT.
* **family_document_bound** — the document-level family map (`--family-map`, doc sha256 -> family id): a family's units
  merge only if no two share a document (else all of them stay single). REPORT-ONLY everywhere, never a gate.
* **known-worse** — the rule applied to each known-worse contrast must NOT recommend; if one would, the rule is NOT
  DISCRIMINATING and reads no-flip (R-POOL / R-SEL / R-COUNT) or KEEP-NO-EVIDENCE absent a revert trigger (R-LLMK: the arm
  is STRUCK unless it beats every known-worse, §D.2).

### §D.2 The rules

* **R-POOL** (`pool_mode = union_quotas`, precondition OI-500): U.head12 vs T10.head12 at today's dense quota 75, on its
  own contrast (the quota is L-DQ's lever with its own rule); lever class LEFT_POOL; known-worse U.ushuf12 vs T10 and
  d25.head12 vs T10. Pilot (probe p05): treatment net +3 (all_judged), worse ret-1061 DISPLACED; known-worse net −8 and −8.
* **R-SEL** — **REPORT-ONLY since Rev 2 (R-114-1: document_first stays OFF; its review is deferred to the Wave 10
  opening with a purpose-built evaluation).** The contrasts below are still computed and printed; none recommends a flip.
  (`selection_mode = document_first`), on the ACTIVE subset only — questions whose >= tau count exceeds the
  ceiling 38 (elsewhere document_first equals the head by construction; the pilot has 3 of 26: ret-1061, 1063, 1125):
  `n_active` >= 8 else UNREADABLE. PRIMARY contrast (owner ruling R-113-5: document_first "flips only if it BEATS the same
  number of passages"): UDF vs U.headN (N = |docfirst38|, the same passage count in rerank order) — direction at the
  §D.1 thresholds, worse-set with lever class DOC_ORDER, and the en/ru cell. UDF vs U12 is REPORT-ONLY (it carries the
  passage-count effect, which is R-COUNT's lever). A NULL lever (UDF == U.headN on every active question) therefore reads
  no-flip however much both gain over U12. Known-worse U.randN (N random >= tau members) vs U.headN. Re-read at L-DQ's
  selected depth (the reader's `--sel-arm`), where more questions are active. Pilot: UDF vs U.headN on the active subset
  0 / 1 / 2 (ret-1125 DOC_ORDER) -> no-flip direction; report-only UDF vs U12 2 / 1 / 0.
* **R-COUNT** (the passage-count lever: `rerank_keep_top` / the ceiling; owner ruling R-113-6): U.headN vs U.head12 AND
  U.headN vs T10.head12, both must hold; lever class DISPLACED. On UheadN vs U12 the worse-set term is VACUOUS (headN is a
  superset of head12, so no question can lose); the load-bearing worse-set is the one vs T10. Known-worse U.fusedN (the same
  count in fused order, no reranker) vs U.head12 — a caveat: it can only separate where the reranker's order matters (where
  the >= tau set is not larger than N, fusedN and headN select largely the same chunks). Pilot: 4 / 0 / 22 and 6 / 0 / 20
  (all_judged); the known-worse is unreadable on the pilot (its fused tail was never judged) and becomes readable on the
  design-B round.
* **R-LLMK** (the LLM-keyword leg — a LIVE lever since R-114-4; this bullet is Rev 2's, Rev 2 R2.2 / R2.3 govern):
  PRIMARY contrast `r_llmk_arm_template` at N = `r_llmk_fixed_n` — **LLMKX@5** (the TRANSLATED leg, R-114-7) — head12 vs
  **T10**.head12. The base is the SHIPPED `rrf_truncate` pool with the image cap and the PRE-FLIP keyword arm (controller
  decision under R-112-5: the keyword leg must not depend on the pool_mode lever); LLMKX@5 = T10 + the leg. Read on the
  **en/ru stratum alone**, BY PRIORITY CLASS, P1 first. The pilot argmax over `r_llmk_grid` (the grid point with the
  largest pilot SAME-cell net vs T10, ties -> the smaller N) is printed REPORT-ONLY; it no longer chooses N.
  SAME cell (en-en = P1 since R-114-8, ru-ru = P2): direction + worse-set, printed by class. CROSS cells: harm only, PER
  PRIORITY CLASS with separate caps (en-ru = P1 and ru-en = P3, lever-class worse <= 1 each; P1 printed first). Harm probes
  are per (cell, class): same:P1, same:P2, cross:P1, cross:P3. Lever
  classes LEFT_POOL and NEWCOMER. Populations governed: on_pair, all_judged and family_collapsed (R2.3, two maps).
  KNOWN-WORSE: STRUCK unless LLMKX@5 beats KNear@5 AND KWRandX@5 (the TRANSLATED random-question-words control) AND
  KFLAT@5, all on the same T10 base (net >= 1 each, every governed population); a question is EXCLUDED from a known-worse
  contrast when EITHER arm carries a RECORDED fall-open flag or the control is absent there, and named (D-10, R2.2);
  `beats_coverage` prints each strike's read coverage. HARM READABILITY: a harm line (a SAME-cell worse-set term, a
  CROSS-cell harm term) is READABLE only where the harm probe KWRandX@5 registers worse > 0 vs T10 in that (cell, class)
  on all_judged, over the probe's non-fall-open questions; otherwise it reads "not demonstrated" (neither a pass nor a
  block). SECONDARY, REPORT-ONLY: U@75 + LLMKX@5 vs U@75 (`r_llmk_secondary_*`).
  LIVE-LEVER DISPOSITIONS. **REVERT-recommended** on any of: P1 net < 0 in any governed population; P1 lever-class worse >
  P1 better; P1+P2 net < 0 (a P2 loss not bought by a higher class). These triggers are read on whatever is readable,
  before anything else, and are NEVER gated by the harm probe (an observed loss is evidence whether or not the probe
  registers one); a trigger resting on family_collapsed is subject to R2.3's two-map and pending-alignment-labels rules
  (REVERT-recommended PENDING ALIGNMENT LABELS). **KEEP-with-evidence** when no trigger fires, everything is readable, every
  term holds (SAME-cell direction + worse-set, CROSS harm per class, the class chain, every known-worse beaten, every harm
  line demonstrable) under BOTH alignment maps, and no question is pending labels. **KEEP-NO-EVIDENCE** (the dark-lever
  ledger records it; R-114-4 turned the leg on ahead of evidence) otherwise with no trigger: UNREADABLE (a missing arm,
  `no_control_question`, `control_absent_from_capture`), a harm line "not demonstrated", struck by a known-worse, or any
  failing term. The deciding evidence then includes the keyword-need set's own reading (lane L-KQ), relayed beside this
  one with no combination rule (R2.5).
  WHERE THE PILOT'S LLMK LABELS COME FROM (report-only argmax table only): L-KW's frozen PILOT capture of its LLMK / LLMKX /
  KNear / KWRand / KFLAT arms and the labels of their selections (L-KW's top-up round, folded into a merged pilot pack /
  pool) are passed to the reader (`--pilot-llmk-capture` — it RE-CARRIES T10 at 0.50 and is merged LAST, §D.0a —,
  `--pilot-pack`, `--pilot-pool`; runline variables ENRU_PILOT_CAPTURE_EXTRA / ENRU_PILOT_PACK / ENRU_PILOT_POOL). The
  pilot capture carries no KWRandX arm, so the pilot table's KWRandX lines read unreadable by absence. Since N is fixed,
  R-LLMK's en/ru reading does not depend on the pilot table.

---

## §R0. Rev 0 (DRAFT, session 111) — history, superseded where §A-§D amend it


> Session 111, lane PK (OI-502). Plan: `eval/reports/session-110/lanes/pk/PLAN.txt` rev 3 (rows 1-4), with
> lane RD's section-E asks (`eval/reports/session-110/lanes/rd/REDESIGN-PLAN.txt` E, asks 1-4). Owner rulings:
> R-110-1, R-110-2, R-110-4, R-110-17 (`eval/reports/session-110/owner-rulings.md`). This file NEVER edits the
> pinned `PREREG-oi341.md` (its §7 no-edit rule is in force); it SUPERSEDES that pack's shape by a new
> pre-registration (PK row 1 option A). Until a pinned-tag line (the PREREG-oi341 form) sits in this file's first 20 lines and the
> tag resolves, `km-eval run --prereg` refuses it (`src/km/evalx/runner.py` `PreregPinError`) — the intended
> state. Trust label of everything this pack produces: **`fable-silver-real`** (a parity/consistency claim,
> never human truth; never a release of the OI-52 exemption). Nothing here is a gate, a verdict or a
> `km.strata_gates` row (LANE-RULES 11; D-IMPL-278 decision 1).

## 1. What is measured, and on what

Requirements 1, 2, 3, 7 of the retrieval redesign (and 6 through §9's broad stratum): do English questions reach
every corpus language (R1), how much worse do non-English questions do on the SAME information need (R2), does
first-class keyword optimisation help its languages beside an untreated control (R3), and does the stack prefer
query-language chunks over equally relevant other-language chunks within one question (R7).

**One superseding pack (PK row 1 (A)):** the OI-341 pack's carried queries + the new strata, ONE pool under ONE
source set, one silver. Carried queries are the OI-341 pack re-keyed by `eval/tools/oi456_rgold_rekey.py
--write-pack` (the write mode; its dry run on today's store: `eval/reports/session-111/lanes/pk/rekey/
rekey-dryrun-summary.json` — `pack.manifest.item_count` 99, `reading.summary.scorable_after_rekey` 247 of 276,
`pack.manifest.strata_counts.visual` 7, i.e. BELOW the blocking visual floor of 8 — see §8 open item O-3).
The pack is re-pooled on the post-W9 store (every pool entry and chunk-frame id dies at a re-ingest).

**Store.** Draws read ONLY the promoted manifest `[intake].manifest_path`. The session-110 top-up is STAGED, not
promoted (OI-504); it is not drawn from. What the draw gains after promotion (by key,
`eval/reports/session-110/lanes/cp/acquisition/live/c08_staged_counts.json`): `counts.es_docs` 25 (today's store: 8 es seed
documents), `counts.en_es_families` 19 (today 3), `counts.en_zh_families` 16 (today 5) — manifest-language counts,
to be re-read on the promoted store's DETECTED languages before the full draw is re-taken.

## 2. The strata

**The REQUIRED pair set is DERIVED** (`eval/tools/oi341x_draw.py` `required_pairs`) from the retrieval
first-class set, the future key `[retrieval.redesign] keyword_languages` (R-110-4; the working name
`[retrieval].keyword_languages` moved under the km.toml-only subtree at session-111 step 0). Until the key exists
the PINNED list {en, ru, zh, es} is read; once it exists a DIFFERENT value REFUSES (a changed first-class set is a
new instrument). Required = en->L, L->en, L->L for every first-class L != en, plus en->C for every CONTROL
language C = {de}. Carried (OI-341): en-en, en-ru, ru-en, ru-ru (+ visual). Drawn here:

| stratum | seeds | seed language | question(s) | notes |
|---|---|---|---|---|
| en-zh | 30 | zh | en | UP TO 10 from the zh members of the en/zh families (family cap 2; 5 families today; the executed draw took 10) |
| zh-zh | = en-zh's 30 | zh | zh | PAIRED: the same seeds, one need unit (never a second draw) |
| zh-en | 30 | en | zh | |
| en-es | 16 | es | en | 8 es documents x doc cap 2 — gross failures only |
| es-es | = en-es's 16 | es | es | PAIRED |
| es-en | 20 | en | es | |
| en-de | 20 | de | en | the UNTREATED CONTROL (R-110-17 / RD D6): read as the control BEFORE any German keyword leg ships; once a de leg ships it is a TREATED stratum and the control is spent |
| family_mirror | 14 | en | en (pair en-en) | the en members of the en/zh + en/es families (echo balancing, §5) |

**Draw rules (code, `oi341x_draw.py`):** seeded (seed 111); doc cap 2 per stratum; FAMILY CAP 2 per parallel
family per stratum; families keyed by ACQUISITION identity (pair_id | a paired member's pair_id by normalised
acquisition_url | the normalised URL — PK p04 rev 2, pinned by test against its committed family table); scan
twins (manifest `scan_of`) are never seeds but stay in the pool; the three deploy markers are excluded by doc_id;
seed chunk language = document language, in {en, ru, zh, es, de}. The EFFECTIVE n of a stratum is its number of
DISTINCT DOCUMENTS drawn (`draw-manifest.json` `strata.<s>.documents_drawn`), reported beside every query count.

**The executed draw** (`eval/reports/session-111/lanes/pk/draw/draw-manifest.json`): `queries` 176, `need_units`
130; `strata.en-zh.documents_drawn` 21, `strata.zh-en` 30, `strata.en-es` 8, `strata.es-en` 20,
`strata.en-de` 19, `strata.family_mirror` 7; `family_side_quota.en-zh.drawn_from_family_side` 10. Seeds and the
need shards are local-only (sha256 in `local_only_sha256`); two executions are identical (`determinism.txt`).

**The PILOT** is a PREFIX of the same draw (`PILOT_SEEDS`): en-zh 6 (+ zh-zh 6), en-es 4 (+ es-es 4), zh-en 4,
es-en 3, en-de 3 = 30 queries / 20 need units (`pilot-qids.json`, `pilot-need-ids.json`).

## 3. Authoring — TWO-STEP (the fix for seed echo)

Step A (`dispatch/D-NEED.txt`): one ENGLISH information-need record per seed (gloss, property asked, answer type,
`answer_quote` = a verbatim substring of the seed). Step B (`dispatch/D-QUESTION-<L>.txt`): one lane per question
language writes one question per need record WITHOUT seeing the seed; a paired unit's two questions come from two
different lanes (neither is a translation of the other). The drawn strata need en, zh and es questions only (en-de
units carry EN questions); `D-QUESTION-de` is kept for a future de->en stratum. Model-free checks (`eval/tools/oi341x_authoring.py`):
`check-needs` (answer_quote verbatim; no run of 4 consecutive seed words in the glosses — SOURCE-verbatim checks,
legal under OI-487), `merge` (join on (need_id, language) -> the qid the DRAW minted; a paired unit missing either
question is dropped WHOLE), question length 4-15 words (zh 6-30 characters).
**Known residual:** the need record is English for every seed — a GLOSS-LANGUAGE asymmetry that moves the R2 gap.

## 4. Pool — sources and depths (re-pre-registered from the PILOT before any full shard is cut)

The OI-341 per-arm depth-10 pool (`eval/tools/oi341_pool_build.py`) PLUS the OI-502 slots, all under ONE source
set for the carried and the new queries:

| slot | depth | source |
|---|---|---|
| `s_lang` | 5 per language | dense top-5 restricted to `chunks.language = L`, L in {en, ru, zh, es, de, und}, pgvector iterative scan scoped to the slot; each list must reach min(5, eligible of L) or the build refuses |
| `s_rr` | 10 | the POINT PATH's own reranked top-10 (`run_point_path` — whatever rerank model / query mode / pool mode the deployed code runs). RD ask 2: re-taken on the Qwen3 rerank over the redesign's UNION pool once those are deployed. Until R-110-14 retires lever B, readings on it carry the label "rerank_translate=ru (non-compliant, R-110-1)" |
| `s_rr_kw` | 10 | PILOT ONLY — the known-worse translate-and-REPLACE rerank: the question translated into the pair's answering-document language, the point path's rerank pool re-scored against it alone |
| `s_tr` | 5 per leg | the redesign's KEYWORD legs on TRANSLATED questions only (R-110-2; RD ask 3: no dense-on-translation arm is built, so none is pooled); supplied by the arm (lane r2); a leg in the question's own language refuses |
| `s_kg` | 5 | the KG arm's top-5 (RD ask 1), supplied by the arm (lane r3) |

Paired seeds are ONE grading unit: the pool builder writes `grading-units.jsonl` (the union of both questions'
pools, graded once against the need) and `labelling-pool.jsonl` (units + unpaired queries).
**Volume** (PK row 3): today's mean 39.355 per query; ceiling 141 per query with every slot at full depth (126
without a dense-on-translation half — which is not built, so 126 applies). Pre-registered FALLBACK: if the
pilot's mean pool exceeds 80 per query, `s_lang` and `s_tr` drop to depth 3 (re-pre-registered here BEFORE
labelling, never applied after). `s_tr` and `s_kg` are not measurable at the pilot (their arms are unbuilt): a
second, POOL-ONLY re-measure on the same 30 pilot queries is taken once they exist, and the depths are
re-pre-registered from that count before any full shard is cut.
**Pooling-bias statement** (rides the pool manifest): pooled recall is measured against relevant chunks some pool
source surfaced; `s_lang` equalises depth across chunk languages, but a relevant chunk below rank 5 in its own
language AND outside every other source's cut is still invisible, so within-language recall stays biased upward.
Numbers from this pool are comparable only with numbers from this pool.

## 5. Labelling and fold

Pass 1 rubric `eval/packs/retrieval-silver/rubric-pass1-oi341x.md` (a NEW file with its own sha: rubric-pass1.md +
the any-language paragraph + need units); pass 2 / pass 3 unchanged; canaries planted PER CHUNK LANGUAGE with the
catch rate reported per language; random negatives' grade>=2 rate per chunk language. The fold runs
`--keep-off-pair --need-groups` (`eval/tools/oi341_gold_fold.py`): every relevant judgment is KEPT and stamped with
`chunk_language` + `doc_language`; the pack manifest reports `pair_reading_excludes`.

## 6. Scoring (`km.evalx.scoring.retrieval`)

* Per PAIR: recall@k over the pair's ON-PAIR judgments (the OI-385 doc-language predicate applied at SCORE time).
  The five OI-341 pairs keep the metric `recall_at_k` and their floors; EVERY other pair is REPORT-ONLY under the
  metric `report_only_recall_at_k` — no gate reads it, so no PASS/FAIL is printed (OI-386). Floors are NOT
  widened: a floor lands only with gold that meets it.
* The suite `recall_at_k` is the macro over the five gated pairs' queries ONLY; the all-pair macro is
  `report_only_recall_at_k_all_pairs`.
* CELLS: one report-only stratum per (query language x chunk language) present — recall@k over the query's
  grade>=2 judgments of that chunk language (on- or off-pair), macro over queries with >= 1 such judgment.
* Rankings are always NAMED: FUSED-BEFORE-RERANK recall@10 and AFTER-RERANK recall@10 (S_rr-inclusive labels).

## 7. The readings (definitions; the committed offline scorer is PK row 4 — owed)

R1 = the en-row cells (en->en/ru/zh/es/de/und). R3 = en->{en, ru, zh, es} beside the en->de control, both
rankings. R2 = the PAIRED gap G(seed) = R@10(en question) - R@10(L question) over the same need unit's relevant set
(sign counts + mean; (b): question phrasing and the gloss-language asymmetry). R7 = within-question D(q) =
R_same(q) - R_other(q) over questions whose relevant set spans the query language and another known language (und/
mixed/visual excluded both sides; a sensitivity row attributes und chunks to their document's language), per
ranking and language pair, ECHO-BALANCED (family seeds from both sides averaged; their difference reported as the
echo estimate), twins collapsed (one relevant unit per aligned passage across a family's copies), grade-3-only
re-read, with n per pair, n_same / n_other distributions, sign split and the share of n_other = 1.
Known-worse arms (report-only): FTS-only (a WIRING check — R_other = 0 by construction); translate-and-replace
(`s_rr_kw`, the only (d) that can fail — predicted: D moves toward the translation's language).
ECHO statistic (`oi341x_authoring.py echo`): share of a question's tokens in its seed, same-script pairs only (zh
Han bigrams — a Python port pinned equal to `km.han_bigrams`; Latin/Cyrillic words minus pinned stopwords); the
known-worse authoring arm is `dispatch/D-SINGLESTEP-CONTROL.txt` on the same 20 pilot units.

## 8. Open items before this can be pinned (each an owner/controller act)

* O-1 the pilot (30 queries, WAVE C after the swap): authoring, pool, labels, echo + (d)(ii) readings — then §4's
  depths re-pre-registered from its measured pool sizes.
* O-2 the OI-456 / OI-467 owner rulings (Q25 / Q16) on the un-re-keyable and OCR-exposed carried judgments — the
  write mode drops `normalized` + MISSING classes and LISTS them; it decides nothing.
* O-3 the re-keyed carried pack reads `visual` 7 < the BLOCKING floor 8 on today's store: re-key on the post-W9
  store and re-count; if still short, a visual top-up draw (the OI-341 `--target visual=N` form) or an owner
  `floor_waiver` — named here, not decided.
* O-4 the row-4 offline scorer (R1/R2/R3/R7, twins collapsed, echo-balanced) committed with its (c) computed on the
  pilot's real emissions.
* O-5 `s_tr` / `s_kg` exist only once lanes r2 / r3 land; the pool-only re-measure then.
* O-6 the S110 top-up promoted (OI-504) and the draw re-taken on the promoted, re-ingested store (the full draw);
  the pilot's labels are a sunk cost at W9 (pool pairs and chunk-frame judgments die).

## 9. The BROAD stratum (requirement 6; RD E.6) — authored AFTER the Wave 9 re-ingest

Items with >= 5 (target 5-15) evidence documents, graded at DOCUMENT level. Substrates: (1) entity hubs — entities
with live claims in 5-30 documents; (2) parallel families with >= 2 active languages; (3) dense neighbourhoods of a
seed passage across >= 5 documents (the NON-graph source — a stratum authored only from KG hubs would favour the KG
arm by construction). Draw: `oi341x_draw.py --broad-substrate N` (dry run on today's store:
`draw/broad-substrate.json` — `entity_hub_supply` 894, `families_multi_language` 12; substrate (3) waits for the
post-W9 embeddings). Authoring: `dispatch/D-BROAD-NEED.txt` + the D-QUESTION lanes unchanged. Readings: context
coverage, cited coverage, disclosure completeness (deterministic, ids) and completeness by meaning (report-only);
known-worse: CONCENTRATE and today's rerank-head-12.

## 10. Refusals (code, not prose)

Draw: a key differing from the pinned first-class list; a required pair no stratum draws; a graphic_dropped seed.
Pool: an `s_lang` list short of min(5, eligible); a supplied `s_tr`/`s_kg` id outside the pool-eligible universe;
an `s_tr` leg in the question's own language; a fan-out width above `resolve_fanout_width`'s k. Fold: a need unit
mixing answering-document languages; a qid in two units. Re-key write mode: writing over a gold directory.
