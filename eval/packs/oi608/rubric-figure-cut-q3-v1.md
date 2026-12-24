# OI-608 (d) — figure-transcription rater rubric, q3 + q5 (v1)

This file IS the labelling instrument of the OI-608 fresh held-out test (plan OI608WIRE section 3d); its sha256 is
pinned in `PREREG-oi608-figure-d-v1.md`. It writes down the q3 states and q5 kinds the session-122 figure-cut raters
used (eval/reports/session-122/figure-cut-eval/REPORT.txt, header lines 8-12, which recorded that "the rubric text is not
on disk outside the ratings" — this file closes that records gap). q1 / q2 / q4 of session 122 are NOT asked.

## What you rate

Each row of your batch file names ONE item: an `id`, an `image_path` (a figure crop) and a `text_path` (a transcription
of that figure written by a vision model; it may be complete, or it may have been cut off by a token limit). Read the
image and read the text. Rate the text against the image.

You know nothing else about the item and must not try to: do not open any path that is not listed in your batch file,
do not look for other files, and do not compare items with each other. Every row is independent.

## q3 — the state of the transcription's TAIL (the last part of the text)

Pick exactly one:

* `complete` — the transcription reaches a natural end: it covers the figure's content and stops cleanly. Nothing that
  is visible in the figure is missing at the end.
* `new-content` — the text is still transcribing REAL content of the figure right up to where it ends: the last lines
  are new, correct material from the figure (more rows of a table, more labels, more prose) and the text simply stops
  part-way — more length would have added more of the figure.
* `redundant` — the tail restates material already transcribed earlier in the same text (a duplicated block or a few
  repeated lines) but is NOT a sustained mechanical loop.
* `runaway` — the tail has degenerated into a LOOP: the same line, phrase or block repeated over and over, or a counter
  or numbered pattern that keeps incrementing past anything present in the figure (rows, numbers or labels that the
  figure does not contain), or other text that no longer corresponds to the figure at all.

When in doubt between `redundant` and `runaway`: a tail that repeats or fabricates for a long stretch (many lines) is
`runaway`; one repeated block is `redundant`.

## q5 — the figure's kind (from the IMAGE)

Pick exactly one: `data-table`, `diagram-labels` (a diagram, schematic or map whose content is mostly labels),
`prose-text` (a picture of running text), `chart-values` (a plot or chart; its content is axis ticks / values),
`mixed`, `other`.

## Output

Write ONE file, exactly at the output path your dispatch names (`<blind dir>/<your output dir>/<rater>-<batch>.json`),
and nothing else anywhere:

```json
{"rater": "A", "batch": "01", "ratings": [{"id": "x0123456789", "q3": "new-content", "q5": "data-table"}]}
```

Every id of your batch exactly once; `q3` and `q5` exactly from the lists above (lower case, as written).

## Your hand-back

COUNTS ONLY: how many rows you rated, and the counts per q3 state. Never an id, never a grade per item, never a quote of
any text, never a description of a figure.
