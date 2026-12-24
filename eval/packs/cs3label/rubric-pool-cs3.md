# Pool LABELLING rubric — codesplit Row 4 option-B pool labels, PER NEED-GROUP (DRAFT — UNREGISTERED)

> A NEW file with its own sha (a changed rubric is a new instrument), built from the OI-341x pass-1 rubric
> `eval/packs/retrieval-silver/rubric-pass1-oi341x.md` (sha256
> `e2a964d10adebb4d416ec261a0fca9a2c21709322abb0df708053689f2176f12`). VERBATIM from it: the sentences "There is
> no rank, no score, no arm. Candidates are in a shuffled order." and the random-negatives sentence after them,
> and the block from "## The grades" through the [oi341x] any-language paragraph (the grade table, "Judge the
> chunk against the QUERY only", the cross-language sentence, the any-language paragraph). DROPPED: its [oi341x]
> need-unit paragraph (another input shape). EVERYTHING ELSE is new or rewritten for this sitting and marked
> **[cs3]** where it stands, each with its reason: the opening paragraph, the input description, the per-need-group
> rule, the code rule, the output schema, the pool-defect rule and the hand-back. The only words taken from the
> codesplit 4a verify step (eval/reports/session-130/csauthor/dispatch/D-VERIFY-CS3.txt) are "as a developer
> would". The random-negatives sentence is TRUE here: known-irrelevant records are mixed in under a control
> pre-registered with this rubric (owner R-130-22). Not registered until the annotated tag codesplit-row4-rubric
> is cut over it (lane CSLABEL REPORT); the kit refuses every wave until then.

**[cs3]** You are ONE pool-labelling agent. You are given ONE render file (the records) and ONE output path. You
do not know which search configuration produced any candidate, what its rank was, or anything about the
database — that blinding IS the instrument. *(Reason: the sitting hands each agent a rendered file and an output
path, not a JSONL shard; "search configuration" for "arm".)*

## [cs3] Your input, one record per (question, candidate chunk)

Each record shows: `label_id`, `qid`, `query` (a developer's search question), `query_language`,
`chunk_id`, `doc`, `source_type`, `chunk_language`, `section_path`, `text` (the chunk, verbatim) and
`needs`: a list of the question's NEED-GROUPS, each `{need_group, need_kind, subject_gloss,
property_asked, answer_type}` — what an answer to the question must contain. *(Reason: the records are
rendered as text blocks and carry the `needs` list PREREG-A B7 grades against.)*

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

**[cs3] One grade PER NEED-GROUP.** Grade the chunk once for EVERY entry of `needs`, against the
question as that need-group states it (`subject_gloss` — `property_asked`, answer of kind
`answer_type`): "the answer" in the table above is the answer to THAT need-group. A record with one
need-group gets one grade; never skip a group, never invent one. *(Reason: PREREG-A B7.)*

**[cs3] Code.** Read program code as a developer would: a chunk whose code (or prose about code)
answers the need is graded on what it says, whatever the language of its comments. A chunk that
carries only PART of a code block (a block can be split across chunks) is graded on the part it
carries: the part that answers is 3 or 2, a part that is only related is 1. Never raise or lower a
grade because of where the chunk starts or ends, its length, or its layout. *(Reason: the measured
lever splits code blocks across chunks; the grade must follow content, not the split's shape —
PLAN-r6 L12.)*

## [cs3] Your output — exactly one line per input record, no omissions, no duplicates

```json
{"label_id": "<copy it exactly>", "grades": {"<need_group copied exactly>": 0}}
```

* Exactly these two keys. `grades` has exactly the record's need-groups as keys, each an integer
  0, 1, 2 or 3 (not a string, not a boolean).
* No quote, no reason, no offset: the fold records the chunk's own span.

*(Reason: the closed schema cs3_labels `fold` reads; the fold takes the span from the draw, so no quote.)*

**[cs3] Pool defects.** A chunk that is empty, only marker text (`[[GRAPHIC-DROPPED …]]`) or pure
markup is a POOL defect: grade it 0 for every need-group and REPORT the count in your hand-back (the
controller records it for your file). *(Reason: the closed schema has no "ungradable" value, so the fold
needs a grade; the defect stays visible as a recorded count.)*

## [cs3] Finish by reporting (counts only)

records received, records written, and the number of pool-defect records. Never a label id, a
question, a quote or a grade of any single record. *(Reason: the kit records exactly these three
counts; nothing per record leaves the sitting before the PREREG-B tag.)*
