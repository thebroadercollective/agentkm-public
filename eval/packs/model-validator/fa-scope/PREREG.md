# FA-B2 retrieval-set probes for Farsi: P-RERANK-FA and P-GENERATE-FA (OI-868, plan step C-RET)

Pre-registered before any endpoint call of these probes (session 142, lane s142-c-ret, 2026-11-15). Nothing below
moves after a number exists; a bar that turns out wrong is reported as wrong, never edited. The frozen state is the
lane commit that first carries this file; the run header records the commit it ran at.

**What it is.** The Farsi sibling of the E9 B2 zh probes P-RERANK and P-GENERATE
(`eval/packs/model-validator/zh-scope/PREREG.md`, sections 3 and 6), same items, same bars, same same-day EN control.
It answers OI-868's retrieval half: "does the served retrieval set handle Persian?" for `km-rerank` and
`km-generate`. It is evidence about the SERVED MODELS, never about the corpus, and it lights no gate row.

**Pack.** AUTHORED, not corpus, not gold, not model output: the zh-scope pack's English and Russian sentences and
glosses, and their Persian renderings in `fa_text.json` (60 sentences, 30 rerank questions, 30 generate questions;
standard Persian letters, half-space where Persian writes it, Persian digits). Runner: `eval/tools/fa_probe_pack.py`.

**Plane.** Through the LiteLLM gateway (`km.common.llm.LLMClient`, self-admitted at km-dispatch), the response cache
busted on every call, `enable_thinking` stated `false` on every chat call (`thinking_kwargs`). Units fan out at the
dispatcher's per-engine cap of the alias (`resolve_fanout_width`); the achieved width (`max_in_flight_at_submit`) is
in `scored.json`. The engine identity of the alias (`km.common.serving.engine_serve_identity`) is read at the start
and the end; a compared field that moves makes the run VOID. km-rerank is refused when its engine reports prefix
caching on (EVAL.19).

## P-RERANK-FA (km-rerank)

Per question: rerank the same ten candidates (gold first in the pack; a tie goes against the gold) and record the
gold's rank; nDCG@10 = 1/log2(rank+1), meaned over 30 questions, in the cells fa-question x {fa, en, ru} documents.
Same-day EN control: the English gloss over the English documents. Reported, not gated: the English gloss over the
Persian documents (the en->fa direction).

**SERVED-ADEQUATELY** iff all hold: nDCG(fa,fa) >= 0.80, nDCG(fa,en) >= 0.65, nDCG(fa,ru) >= 0.55 (sanity floors,
uncalibrated, as the zh pack's), **and** nDCG(fa,fa) >= nDCG(en,en control) - 0.10 (the verdict-bearing clause), and
30 of 30 questions scored. Any clause false with 30 scored: **NOT-ADEQUATE**. Fewer scored: **INCOMPLETE**. The
weakest cell is reported whatever the verdict.

Known limit, stated before the run: the zh run of the same items saturated (every cell 1.0,
`docs/plans/evolution-2/e9-zh-first-class-plan.md:587`). Seven to nine of each question's ten negatives come from
another domain, so the floors are weak; a SERVED-ADEQUATELY here says the reranker is not broken on Persian, not that
it ranks Persian as well as English on a realistic candidate set.

## P-GENERATE-FA (km-generate)

Per question, three arms in the same sitting, each a composition over three numbered sources (gold first) under the
zh pack's system prompt, `max_tokens` 512, temperature 0: **fa** (Persian question, Persian sources), **en_control**
(English gloss, English sources), and, reported only, **fa_q_en_src** (Persian question, English sources). Every
answer is checked by the REAL deterministic `km.retrieval.post_checks.citation_check` (fa is in `[languages].active`,
so the sentence splitter has the Persian branch; the runner refuses otherwise).

The fa answer-language clause, per answer: Arabic-script letter share >= 0.30 (`km.common.lang.script_shares`), zero
Cyrillic, zero Han, and zero Arabic yeh / kaf (U+064A, U+0643). Latin is not vetoed (designators and units).

**SERVED-ADEQUATELY** iff fa citation-fail rate <= en_control citation-fail rate + 0.05 **and** at least 27 of the 30
fa answers pass the answer-language clause, with 30 of 30 scored. Otherwise **NOT-ADEQUATE** (30 scored) or
**INCOMPLETE**.

Known limit: a simplified stand-in for the composer (no router, no retrieval, no page cites); the composer's own Farsi
behaviour is TC-FA-8's business.

## Twin run and consequence

Each probe runs twice, A then B, same day, cache busted. A is the reading of record; if A and B give different
verdicts the probe reads NO READING. A VOID (identity moved) is NO READING.

=== TEST CARD ===
C0 DECISION
  PASS -> record OI-868's retrieval half as discharged for that alias on Persian, cited by the Farsi gate packet (Q19) as served-set evidence
  FAIL -> file the alias's Persian finding in open-items with its failing clauses and carry it into the Farsi gate packet as risk R-F3 for the owner; no lever moves
  NO READING -> keep OI-868's retrieval half open and re-run this probe at the next retrieval sitting, naming the cause (incomplete, void, or twin disagreement)
C1 IRRELEVANCE AUDIT
  IRRELEVANT-PAIRS: the same fa answer with ASCII instead of Persian digits, with NBSP / narrow NBSP / thin space for each space, or with the half-space as a space scores the same; the gold's rank does not depend on the order of the negatives
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#C1 P-GENERATE variant thin_space: scores equal to the original=1
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#C1 P-RERANK gold rank invariant under a permutation of the negatives=1
  ATTRIBUTION: every NOT-ADEQUATE names its failing clauses (scored.json "clauses"), and every failing fa answer carries its citation and language records (shares, Arabic yeh/kaf count) in raw.jsonl
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#ATTRIBUTION P-GENERATE KNOWN-BAD Arabic yeh/kaf orthography: failing clauses=['answer_language']
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#ATTRIBUTION P-RERANK KNOWN-BAD 29 of 30 scored: failing clauses=['complete']
C2 CORPUS FITNESS
  ITEM AUDIT: every Persian string in standard letters (zero Arabic yeh/kaf), every rerank candidate carries fa, en and ru text, the gold first in every item
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#C2 PACK AUDIT: fa_pairs=60
  COUNTS: 60 Persian sentences, 30 rerank questions, 30 generate questions (the zh pack's items one for one)
    EVIDENCE: eval/packs/model-validator/zh-scope/manifest.md#| `p-rerank/queries.jsonl` | 30 |
C3 PASSABILITY
  KNOWN-GOOD PASSES: synthesized outputs (R-139-13) — gold ranked first in every cell; the fa source sentence itself, cited — pass each probe's whole rule
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#P-RERANK KNOWN-GOOD all gold first: whole rule PASS
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#P-GENERATE KNOWN-GOOD fa source sentence cited [1]: whole rule PASS
  KNOWN-BAD FAILS: fa cells with the gold second; an English answer; Arabic yeh/kaf orthography; a second Persian sentence without a marker (fails only if the splitter splits Persian) — each fails the whole rule
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#P-RERANK KNOWN-BAD fa cells gold second, en control gold first: whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#P-GENERATE KNOWN-BAD second fa sentence uncited (splitter splits Persian): whole rule FAIL
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#P-GENERATE KNOWN-BAD answer in English: whole rule FAIL
C4 REPEATABILITY
  P_SAME_KNOWN_BETTER: 0.988 — the binding count bar (27 of 30) at a per-answer pass rate of 0.97 (exact binomial); at 0.95 it is 0.939, below the floor: a model between 0.80 and 0.97 is not decisively read and is reported so
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#P(pass | per-answer ok rate 0.97)
  P_SAME_KNOWN_WORSE: 0.963 — the same bar fails at a per-answer pass rate of 0.75 (0.877 at 0.80)
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#P(fail | per-answer ok rate 0.75)
  RERUN: the self-test twice, byte-identical; the live legs run twice (A, B) and a verdict disagreement is NO READING
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-rerun-cmp.txt#RERUN two runs byte-identical=1
  DETERMINISTIC SCORING: the scorers are integer counting and deterministic checks over frozen outputs; run twice in one process, byte-identical
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#DETERMINISM scorers twice byte-identical=1
STAGING
  ZERO-COST: C0-C3 above are shown by the self-test, which makes no model call and reads no database; the live legs cost 30 x 5 km-rerank calls and 30 x 3 km-generate calls per run, twice
    EVIDENCE: eval/reports/session-142/lanes/c-ret/probes/fa-probe-selftest/self-test.out#SELF-TEST VERDICT: PASS
END TEST CARD
