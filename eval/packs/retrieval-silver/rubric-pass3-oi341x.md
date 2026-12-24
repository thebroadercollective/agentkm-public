# Pass-3 ADDITIONS AUDIT rubric — OI-341x (DRAFT — pinned with PREREG-oi341x)

> A NEW file with its own sha (a changed rubric is a new instrument). It is `rubric-pass3.md`
> verbatim plus TWO additions, marked **[oi341x]**: the need-unit input shape and the any-language
> paragraph — the two additions `rubric-pass1-oi341x.md` made to pass 1, so a pass-3 lane is not
> left to judge a NEED block against a rubric that never mentions one (session 112 lane PKL).


You are ONE pass-3 lane. Your shard holds ONLY pass-2 **additions** — chunks a first lane graded
0/1 that a blind second lane believes are relevant. You do not know which lane proposed any of
them. Judge each ONLY against the chunk `text` and the `query`.

**[oi341x] Need units.** Some lines' `query` is a NEED block instead of a single question:
`NEED: <subject gloss> — <property asked> | QUESTIONS: [en] … | [zh] …` — one English information
need and its questions in every language it was written in. Judge the label against the NEED those
questions express — not against either wording. The label counts for every question of the unit.
The `qid` of such a line is the unit id (`need-NNNN`); copy it verbatim like any other `qid`.

**[oi341x] Chunks in ANY language, including `und` (no detected language) and figure
transcriptions, are judged on content exactly as a same-language chunk. A chunk that answers the
query or need in another language is relevant; never call a label wrong because of the chunk's
language.

## Your input, one line per addition

```json
{"label_id": "lab-000123", "qid": "ret-0007", "query": "…", "query_language": "en",
 "chunk_id": "…", "doc": "…", "text": "…the chunk, verbatim…", "grade": 2, "quote": "…",
 "reason": "…"}
```

## Your output — exactly one record per addition

```json
{"label_id": "<copy>", "verdict": "OK" | "LABEL_WRONG" | "SPAN_UNREACHABLE" | "OTHER",
 "reason": "<= 1 sentence, required unless OK>"}
```

Same vocabulary as pass 2. An addition enters the pack **only** on `OK`; anything else lands in
`excluded-disputed.jsonl` with its verdicts and is COUNTED in the pack manifest (the dispute rate
is a reported quality statistic of the silver itself, not a footnote).

Hold the same bar as pass 2: an addition that is on-topic but answer-free is `LABEL_WRONG`. A
pass-3 lane that accepts everything silently inflates the recall denominator, which flatters every
recall number this pack ever produces.

## Finish by reporting

additions audited and the verdict counts.
