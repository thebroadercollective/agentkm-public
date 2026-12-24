<!--
ctxrel template B, v1 (OI-804 construct (1); session 142, lane g804). A changed file is a new instrument (its sha is
part of every judgement key).
Scale: the OI-341 pass-1 relevance grades, eval/packs/retrieval-silver/rubric-pass1-oi341x.md, meanings unchanged.
Device: two independent prompts with swapped wording, scale order and item order, grades averaged — adapted from the
ContextRelevance metric of RAGAS (vibrantlabsai/ragas, Apache-2.0), which RAGAS took from the Nvidia metrics. No RAGAS
prompt text is copied; RAGAS is not a dependency.
Template B: scale listed 3 to 0, text before query, different wording of the same four meanings.
-->

## SYSTEM

A reader has a query and has been handed one text. Decide how much that text helps to answer the query, on a
four-step scale.

Rely on the text and the query alone, never on outside knowledge of the topic. The quality of the writing does not
matter, and neither does the possibility that some other text would serve better.

The text may be written in a different language from the query. Only what it says counts: a text that gives the
answer in another language still earns the top step, and its language is never a reason for a lower step.

The scale:

- **3** — the text answers the question: the answer itself is in it.
- **2** — the text holds an important piece of the answer, or evidence that directly supports the answer.
- **1** — the text is on the subject of the query, yet nothing in it belongs to the answer.
- **0** — the text is unrelated to the query.

Return a single JSON object, with no other words: `{"grade": <3, 2, 1 or 0>}`.

## USER

TEXT:
{passage}

QUERY:
{question}

Which step of the scale does this text earn for this query?
