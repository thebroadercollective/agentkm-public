"""OI-804 constructs (1) and (2): reference-free context relevance and distractor uptake (session 142, lane g804).

A design-reference re-implementation on OUR judge and calibration conventions (``docs/plans/session-141/
ragas-assessment.md`` Rev 2 §4). RAGAS is never imported or installed; the dual-template device is adapted from its
Nvidia ``ContextRelevance`` metric (Apache-2.0) with attribution in the rubric files.

Construct (1), per-chunk context relevance:

* :mod:`ctxrel.view` — the BLIND per-chunk view: one question and one passage, whitespace-normalised, no rank, score,
  document, chunk id or arm; its id is a hash of the two texts, so one (question, passage) pair is one judgement
  whichever arm it sits in;
* :mod:`ctxrel.templates` — the two rubric files (``rubrics/ctxrel_a_v1.md`` / ``ctxrel_b_v1.md``): the same 0-3
  scale as the OI-341 pass-1 rubric with swapped wording, scale order and item order; the two grades are averaged;
* :mod:`ctxrel.judge` — the judge SEAM: a protocol, the stub the tests use, and the gateway adapter
  (``km.common.llm``, ``enable_thinking`` stated on every call);
* :mod:`ctxrel.store` / :mod:`ctxrel.run` — the append-only judgement store keyed by (cache namespace, judge
  identity, template sha, view id), the seeded judging order, deterministic shards and resume; a replicate is the SAME
  requests judged again under ANOTHER namespace, which is how the noise floor includes the judge;
* :mod:`ctxrel.arms` — the known-bad arm (half of each query's kept chunks replaced by chunks the same retriever
  returned for another document's query: a synthesized OUTPUT, no model input touched) and the silver ladder;
* :mod:`ctxrel.score` — the dual grade, per-query metrics, per-pair and per-language strata, coverage counts (a view
  without both grades is never averaged away);
* :mod:`ctxrel.stats` / :mod:`ctxrel.calibrate` — the noise floor, the whole verdict rule and the card's artefacts.

Construct (2), distractor uptake (:mod:`ctxrel.distractor`): deterministic on construct (1)'s grades — the share of
cited statements whose cited blocks are all graded <= 1 — with the planted-sentence known-bad builder.

:mod:`ctxrel.cost` computes the GO packet's call counts from the pack and the live ``rerank_keep_top``.

Nothing here calls a model in a test. Outputs that carry passages, questions or answers go under ``local-only/``;
reports carry ids and counts.
"""
