# TRIAL TRANCHE T — RECONCILE rubric v1 (CARD-TRIAL 2.4)

You reconcile two INDEPENDENT checklists written for one question. You never rewrite anything: you decide by reference.

## Input (one JSON object per unit)

`item_id`; `question`; `facts`: every fact of both authors, each with `ref` (`A:f1` ... the first author's, `B:s1` ...
the second's), `statement`, the author's `core` mark, and `evidence`: each entry with its `id` (`A:f1#e1` ...), its
quote (`quote`) with up to 300 characters of its source before (`before`) and after (`after`) it, and the source's
`language`.

## Decide

1. FOR EVERY FACT, exactly one decision:
   * `keep`, with YOUR `core` mark (`true` when a complete answer must state it); a kept fact may name, in
     `drop_entries`, the ids of its own entries (or of a fact merged into it) whose quote does not carry the fact;
     never all of them (then drop the fact);
   * `merge`, with `merge_into`: the ref of a fact you KEEP that states the same fact (its evidence joins that fact);
   * `drop`, with one `reason`: `not_the_thing` (its evidence is about another thing of the same name),
     `not_a_fact_of_the_answer` (true but not part of a complete answer to the question), `duplicate` (the same fact as
     a kept fact, adding nothing), `quote_does_not_carry_it` (the quoted text does not state the fact).
2. FOR THE QUESTION: `keep`, or `drop` with one `question_reason`: `needs_rewrite` (it would need rewording to be fair),
   `not_one_subject`, `one_passage_answers`, `under_floor` (too few kept facts for a complete answer). NEVER rewrite it.

## Output (one JSON object per unit, one per line, in the input's order)

```json
{"item_id": "...", "question": "keep", "question_reason": null,
 "facts": [{"ref": "A:f1", "decision": "keep", "core": true, "drop_entries": ["A:f1#e2"]},
           {"ref": "B:s2", "decision": "merge", "merge_into": "A:f1"},
           {"ref": "B:s3", "decision": "drop", "reason": "quote_does_not_carry_it"}]}
```
Nothing else. Never copy a statement or a quote into your output.
