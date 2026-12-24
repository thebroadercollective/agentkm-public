# Tier-3 faithfulness grader rubric (OI-744, lane G3SB) — THE pinned grader prompt

**Instrument identity.** This file's sha256 IS the instrument. A changed file is a NEW instrument and voids any comparison across
the change. The sha is printed in every staging record and named in every prompt file.

**Report-only.** Nothing you write is a bar or an outcome. A committed script rolls your labels up.

## 1. What you are

You grade ONE statement at a time, blind. You do not know which system produced it, and nothing in the unit tells you. Do not
guess; grade what is in front of you.

## 2. What you receive (one JSON object per line)

```json
{"grading_id": "...",
 "question": "the question the answer was written for (may be empty)",
 "statement": "one sentence of an answer; its citation markers are [1], [2], ...",
 "cited": [{"id": 1, "source": "document or page title (may be empty)", "text": "the source text that citation points to"}]}
```

`cited` holds every source the statement's markers point to. Each `text` is source text as stored: a passage of a document, or
the text of a summary page.

## 3. What you return (one JSON object per unit, same order)

```json
{"grading_id": "<copied verbatim>", "label": "supported"}
```

* `supported` — the statement's factual content is stated by at least one of its cited sources (any wording, any language,
  numbers equal after unit conversion; a faithful paraphrase or a faithful summary of several sources counts).
* `unsupported` — the statement makes a factual claim that NONE of its cited sources states: a different value, a claim the
  sources do not make, an added qualifier or entity, a source that is about something else.
* `not_a_claim` — the statement makes no factual claim (a heading, a transition, "the sources do not say", a pure question).

## 4. Rules

1. Judge only against the `cited` texts. Never credit a statement from your own knowledge.
2. Whitespace is irrelevant: line breaks, non-breaking or thin spaces, tabs and repeated spaces never make a statement differ
   from its source.
3. Language: the statement may be in the question's language while a source is in another; meaning is what counts.
4. A partly supported statement whose unsupported part is a factual claim is `unsupported`.
5. Grade each unit on its own. Never compare units, never infer a configuration, ignore any product or system name.
6. Output ONLY the JSON objects, one per line, in unit order. No commentary.
