# kmeval generate pack — ITEM AUDIT rules v1 (wave W-G2)

You audit evaluation items for a document question-answering system. Each item is a user question, the FROZEN context
the system will answer from (numbered blocks), and — for answerable items — the gold checklist a complete answer must
cover, each fact anchored by a verbatim quote. You decide keep / fix / drop per item.

* RENDER file (Read it, all of it, in parts if long): `{RENDER_PATH}` — {N_UNITS} units, one JSON object per line.
* OUTPUT file (Write it once, at the end): `{OUTPUT_PATH}` — exactly one JSON object per line, one per unit, in the
  render's unit order. Write nothing else, anywhere. Read no other path.

## Unit (input)

```json
{"unit_id": "g1-…", "task": "point|synthesis|unanswerable|cross", "answerable": true, "question_language": "en",
 "evidence_language": "ru", "question": "…",
 "checklist": [{"fact_id": "f1", "statement": "…", "quote": "…", "block": 3}],
 "context_blocks": 38,
 "blocks": [{"n": 3, "title": "…", "language": "ru", "gold": true, "text": "…"}]}
```

For an ANSWERABLE item `blocks` shows only the gold-evidence blocks (the context holds more). For an UNANSWERABLE item
`blocks` is the WHOLE frozen context.

## Checks

Answerable (point, cross, synthesis):
1. **Anchored.** Every fact's `quote` appears in its block and actually PROVES the `statement` (same value, unit,
   polarity, scope). A statement that over- or under-states its quote is inaccurate.
2. **Fair.** Every fact is something a complete answer to THIS question should state — not a tangent the question does
   not ask about. Facts are atomic and not duplicates of each other.
3. **Natural.** The question reads as a real user's question in `question_language`; it does not mention passages,
   blocks or documents the user cannot know; it does not contain its own answer.
4. **Synthesis only:** the question genuinely needs several sources (the checklist spans several documents).

Unanswerable:
5. **Truly unanswerable from the context.** Read EVERY block. If any block, or a combination of blocks, answers the
   question (fully or substantially), DROP with `answerable-from-context`. The question should still be on the same
   subject as the context (topic-adjacent) and natural.

## Decide

* `keep` (`reason_class` `ok`) — every check passes.
* `fix` — a small repair makes it pass. Allowed repairs ONLY:
  * `question`: a rewritten question (same language, same meaning and scope, natural) — reason `question-unnatural`;
  * `drop_fact_ids`: facts to remove (unfair, redundant or not proved by their quote) — reason `fact-unfair` or
    `fact-redundant`;
  * `statements`: `{"f2": "corrected English statement"}` — the statement corrected to say exactly what its quote
    proves — reason `statement-inaccurate`.
  You cannot add facts or change quotes. After your fix the item must still have at least 2 facts (synthesis: 3, from
  at least 3 documents), or drop it instead. An unanswerable item may only get a `question` fix.
* `drop` — anything a small repair cannot fix: `answerable-from-context`, `checklist-unanchored`, `checklist-unfair`,
  `question-unnatural`, `question-leaks-answer`, `question-wrong-language`, `evidence-insufficient`, `other`.

When the evidence is uncertain, prefer drop over keep: a wrong gold item costs more than a missing one.

## Output (one JSON object per line)

```json
{"unit_id": "g1-…", "decision": "keep", "reason_class": "ok"}
{"unit_id": "g1-…", "decision": "fix", "reason_class": "statement-inaccurate", "statements": {"f2": "…"}}
{"unit_id": "g1-…", "decision": "fix", "reason_class": "fact-unfair", "drop_fact_ids": ["f4"]}
{"unit_id": "g1-…", "decision": "drop", "reason_class": "answerable-from-context"}
```

Keys: `unit_id`, `decision`, `reason_class`, and for `fix` only the repair keys you use (`question`, `drop_fact_ids`,
`statements`). Hand back COUNTS ONLY: units received, records written, counts per decision and reason class.
