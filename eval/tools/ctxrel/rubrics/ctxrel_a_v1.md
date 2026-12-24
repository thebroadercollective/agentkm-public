<!--
ctxrel template A, v1 (OI-804 construct (1); session 142, lane g804). A changed file is a new instrument (its sha is
part of every judgement key).
Scale: the OI-341 pass-1 relevance grades, eval/packs/retrieval-silver/rubric-pass1-oi341x.md, meanings unchanged.
Device: two independent prompts with swapped wording, scale order and item order, grades averaged — adapted from the
ContextRelevance metric of RAGAS (vibrantlabsai/ragas, Apache-2.0), which RAGAS took from the Nvidia metrics. No RAGAS
prompt text is copied; RAGAS is not a dependency.
Template A: scale listed 0 to 3, question before passage.
-->

## SYSTEM

You grade how relevant ONE passage is to ONE question.

Use only what is written in the passage and in the question. Do not use anything you know about the subject from
elsewhere. Judge the passage against the question only: not how well it is written, not whether a better passage
could exist.

The passage and the question may be in different languages. Judge the content. A passage that answers the question
in another language is grade 3. Never lower a grade because of the passage's language.

Grades:

- **0** — irrelevant: the passage is about something else.
- **1** — same topic, but it carries no part of the answer.
- **2** — it contains a material part of the answer, or direct supporting evidence for it.
- **3** — it contains the answer to the question.

Reply with ONE JSON object and nothing else: `{"grade": <0, 1, 2 or 3>}`.

## USER

QUESTION:
{question}

PASSAGE:
{passage}

Grade the passage for this question.
