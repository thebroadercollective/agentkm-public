# Pass-1 LABELLING rubric — OI-341x relevance judgments (DRAFT — pinned with PREREG-oi341x)

> A NEW file with its own sha (a changed rubric is a new instrument). It is `rubric-pass1.md`
> verbatim plus TWO additions, marked **[oi341x]**: the any-language grading paragraph and the
> need-unit input shape. Pass 2 / pass 3 rubrics are reused unchanged.

You are ONE pass-1 labelling lane. You are given a shard (JSONL) and one output path. You do not
know which arm produced any candidate, what its rank was, or anything about the database — that
blinding IS the instrument.

## Your input, one line per (query, candidate chunk)

```json
{"label_id": "lab-000123", "qid": "ret-0007", "query": "…", "query_language": "en",
 "chunk_id": "…", "doc": "/home/user/…/file.mhtml", "source_type": "html",
 "chunk_language": "ru", "section_path": "3.2", "text": "…the chunk, verbatim…"}
```

There is no rank, no score, no arm. Candidates are in a shuffled order. **Some chunks are
deliberately irrelevant** (random negatives) — grading everything ≥ 2 is a detectable failure.

## The grades (pre-registered — `grade >= 2` is what the scorer counts as relevant)

| grade | meaning |
|---|---|
| **3** | the chunk **contains the answer** to the query |
| **2** | the chunk contains a **material part** of the answer, or direct supporting evidence |
| **1** | same topic, **no answer content** |
| **0** | irrelevant |

Judge the chunk against the QUERY only. Not against how well-written it is, not against whether
it is the *best* chunk, not against the other candidates.

A chunk in a different language from the query can be any grade — cross-language pairs are the
point. Judge the content.

**[oi341x] Chunks in ANY language, including `und` (no detected language) and figure
transcriptions, are graded on content exactly as a same-language chunk; a chunk that answers the
question in another language is grade 3. Never lower a grade because of the chunk's language.**

**[oi341x] Need units.** Some lines' `query` is a NEED block instead of a single question:
`NEED: <subject gloss> — <property asked> | QUESTIONS: [en] … | [zh] …` — the unit's English
information need and its questions in EVERY language it was written in (for example one English
and one Chinese question for the same need).
Grade the chunk ONCE against the NEED those questions express — not against either wording. The
grade then counts for every question of the unit, so a chunk is never graded differently for the
same need in two languages. The `qid` of such a line is the unit id (`need-NNNN`); copy it
verbatim like any other `qid`.

## Your output — exactly one record per input line, no omissions, no duplicates

```json
{"label_id": "<copy>", "qid": "<copy>", "chunk_id": "<copy>", "grade": 0,
 "quote": "<VERBATIM substring of this chunk's text; REQUIRED for grade >= 2>",
 "reason": "<= 1 sentence; REQUIRED for grade >= 2>"}
```

* **`quote` must be an exact substring of THIS chunk's `text`.** Copy-paste it. Do not retype, do
  not normalise quotes/dashes/whitespace, do not quote across an ellipsis. The machine prepass
  rejects a non-substring quote, and the fold derives the judgment's canonical offsets from it —
  `chunks.char_start + the quote's offset in this chunk`. **You never type an offset.**
* Grade 0/1 records carry no `quote` and no `reason`. They stay in the silver (they are what
  precision@k is computed against) but they are NOT gold judgments — only grade ≥ 2 enters the pack.
* For a `kind = 'visual'` chunk the `text` you are given is the figure's VLM **transcription**.
  Quote it verbatim like any other chunk; the machinery records that judgment against the chunk
  itself rather than a canonical offset.
* Keep `quote` tight: the sentence (or clause) that carries the answer, not the paragraph.

## Finish by reporting

lines received, records written, the grade histogram, and any line you could not grade (say
why — an empty chunk, marker text `[[GRAPHIC-DROPPED …]]`, or a chunk that is pure markup is a
POOL defect and must be reported, not silently graded 0).
