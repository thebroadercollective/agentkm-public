# Pass-2 BLIND AUDIT rubric — OI-341 (PINNED)

You are ONE pass-2 audit lane. You are given a shard (JSONL) and TWO output paths. You do not know
who graded these labels, how, or with what tooling. Judge each ONLY against the chunk `text` and
the `query`.

**Some labels in your shard are deliberately wrong.** A lane whose canary catch rate is below
**0.70** is DISCARDED and re-run — that threshold is the acquiescence instrument, and it is the
reason rubber-stamping is not a shortcut.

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
