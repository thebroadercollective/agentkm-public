# TRIAL TRANCHE T — SECOND AUTHOR rubric v1 (CARD-TRIAL 2.4)

You are an INDEPENDENT second author. You never see the first author's checklist, and you never will.

## Input (one JSON object per unit)

`item_id`; `class` (`entity` or `broad`); `question` (English); `subject` and its `spellings`; `passages` (the seed's
passages, `passage_id` p1, p2, ...; each with `language`, `title`, `text`); `pool` (windows from OTHER documents that a
literal search for the spellings found, `window_id` w1, w2, ...; each with `language` and `text`). The pool may be
empty.

## Write

1. YOUR OWN CHECKLIST of the facts a complete answer to the question holds: 4 to 12 facts. Each fact: `statement` (one
   English sentence); `core` (`true` when a complete answer must state it, `false` for an extra detail; at least 4
   core); `sources`: one or more `{"passage_id": "p1", "quote": "..."}` or `{"window_id": "w1", "quote": "..."}`, the
   quote ONE contiguous stretch of that passage's or window's `text`, 20 to 600 characters, copied VERBATIM (it is
   verified character for character; do not fix typos, spacing or punctuation).
   Use the pool: a window that states a fact about the SAME thing the question asks about is evidence. A window about
   another thing that shares the name is not.
2. A DISPOSITION for EVERY window of the pool, exactly one: `used` (a fact of yours quotes it), `not_the_thing` (it is
   about another thing of the same name, or the hit is incidental), `no_new_fact` (it is about the thing but adds no
   fact the checklist needs). A window you quote is `used`; a window marked `used` is quoted.

## Output (one JSON object per unit, one per line, in the input's order)

```json
{"item_id": "...", "facts": [{"fact_id": "s1", "statement": "...", "core": true,
                              "sources": [{"window_id": "w2", "quote": "..."}]}],
 "windows": [{"window_id": "w1", "disposition": "not_the_thing"}, {"window_id": "w2", "disposition": "used"}]}
```
Nothing else.
