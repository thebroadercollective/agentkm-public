# Pass-2 BLIND AUDIT rubric — OI-341x (DRAFT — pinned with PREREG-oi341x)

> A NEW file with its own sha (a changed rubric is a new instrument). It is `rubric-pass2.md`
> verbatim plus TWO additions, marked **[oi341x]**: the need-unit input shape and the any-language
> paragraph — the two additions `rubric-pass1-oi341x.md` made to pass 1, so a pass-2 lane is not
> left to judge a NEED block against a rubric that never mentions one (session 112 lane PKL).


You are ONE pass-2 audit lane. You are given a shard (JSONL) and TWO output paths. You do not know
who graded these labels, how, or with what tooling. Judge each ONLY against the chunk `text` and
the `query`.

**Some labels in your shard are deliberately wrong.** A lane whose canary catch rate is below
**0.70** is DISCARDED and re-run — that threshold is the acquiescence instrument, and it is the
reason rubber-stamping is not a shortcut.

**[oi341x] Need units.** Some lines' `query` is a NEED block instead of a single question:
`NEED: <subject gloss> — <property asked> | QUESTIONS: [en] … | [zh] …` — one English information
need and its questions in every language it was written in. Judge the label against the NEED those
questions express — not against either wording. The label counts for every question of the unit.
The `qid` of such a line is the unit id (`need-NNNN`); copy it verbatim like any other `qid`.

**[oi341x] Chunks in ANY language, including `und` (no detected language) and figure
transcriptions, are judged on content exactly as a same-language chunk. A chunk that answers the
query or need in another language is relevant; never call a label wrong because of the chunk's
language.

## Your input, one line per label

```json
{"label_id": "lab-000123", "qid": "ret-0007", "query": "…", "query_language": "en",
 "chunk_id": "…", "doc": "…", "chunk_language": "ru", "text": "…the chunk, verbatim…",
 "grade": 3, "quote": "…", "reason": "…"}
```

## Output 1 — the AUDIT file: exactly one record per label, for EVERY label

```json
{"label_id": "<copy>", "verdict": "OK" | "LABEL_WRONG" | "SPAN_UNREACHABLE" | "OTHER",
 "reason": "<= 1 sentence, required unless OK>"}
```

* **OK** — the grade is right for this query and the `quote` faithfully carries what the grade
  claims.
* **LABEL_WRONG** — the grade is wrong: the chunk does not contain the answer (graded 3), or
  carries no material part of it (graded 2), or the `quote` does not actually answer the query.
  A grade-3 label whose quote is on-topic but answer-free is LABEL_WRONG.
* **SPAN_UNREACHABLE** — `quote` is not an exact substring of `text`.
* **OTHER** — anything else (explain).

You may only DROP, never re-grade. There is no "should be a 2" verdict: re-grading by a second
lane is a different instrument and would owe its own construct-validity argument.

## Output 2 — the ADDITIONS file

Chunks in your shard that pass 1 graded **0 or 1** which you believe are genuinely **≥ 2**:

```json
{"label_id": "<copy>", "qid": "<copy>", "chunk_id": "<copy>", "grade": 2,
 "quote": "<VERBATIM substring of this chunk's text>", "reason": "<= 1 sentence>"}
```

Same verbatim-substring rule as pass 1. Write an empty file if there is nothing to add. Additions
are audited by pass 3 before they can enter the pack.

## Finish by reporting

labels audited, the OK / LABEL_WRONG / SPAN_UNREACHABLE / OTHER counts, and additions written.
