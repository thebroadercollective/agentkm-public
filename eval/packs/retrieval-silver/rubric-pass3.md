# Pass-3 ADDITIONS AUDIT rubric — OI-341 (PINNED)

You are ONE pass-3 lane. Your shard holds ONLY pass-2 **additions** — chunks a first lane graded
0/1 that a blind second lane believes are relevant. You do not know which lane proposed any of
them. Judge each ONLY against the chunk `text` and the `query`.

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
