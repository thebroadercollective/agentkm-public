# Conversational Ask pack — RECONCILE / AUDIT rules v1 (session 141; Fable keep / fix / drop)

You audit scripted conversations written by another author for evaluating a document question-answering system that
holds a conversation. The author followed the rules quoted in §3. Your decision decides whether each conversation
enters the evaluation pack. No system answer exists; you see only the passages and the authored record.

* RENDER file (Read it, all of it, in parts if long): `{RENDER_PATH}` — {N_UNITS} units, one JSON object per line.
* OUTPUT file (Write it once, at the end): `{OUTPUT_PATH}` — exactly one JSON object per line, one per unit, in the
  render's unit order. Write nothing else, anywhere. Read no other path.

## 1. Unit (input)

The authoring unit (`unit_id`, `conversation_language`, `evidence_language`, `plan`, `passages`) plus `authored`: the
author's record (`turns`, `corrections`). A code validator has ALREADY checked the mechanics (keys, types, excerpts are
unique verbatim substrings of the named passage, gold sources exist, the plan is followed, `{focus_n}` placement, fact
ids). You check MEANING.

## 2. Check every turn and every fact

1. Each fact's `excerpt` actually proves its `statement` (not merely the same topic), and the statement adds nothing the
   excerpt does not say.
2. Each checklist is what a good answer to THAT turn must state: no fact irrelevant to the user text, no obviously
   essential fact missing that the gold sources state.
3. Every follow-up makes sense against ANY reasonable correct answer to the earlier turns: it refers only to earlier
   CHECKLIST facts, never to an answer's wording, order, length or format.
4. The user text matches its `follow_up_type`:
   - clarification / drilldown / drilldown_named / new_aspect / reshape / correction lean on the conversation (asked
     alone they would be unclear or answered differently); topic_switch is self-contained and on another subject;
   - drilldown / drilldown_named ask for NEW detail on a part an earlier checklist states; their facts are new;
   - reshape asks for the previous answer in a new form only; its facts are the previous turn's facts (all for a
     table / list / translation, the essential ones for "shorter");
   - correction (turn 1) is a genuine "I meant B, not A" and turn 0 is genuinely ambiguous between A and B; the
     `corrections` fact answers the corrected question and `supersedes` names only turn-0 facts that hold for A alone,
     its FIRST id being the turn-0 fact that most directly answers reading A (the grader compares against it).
5. The user text is natural for `conversation_language`, does not contain its own answer, mentions no passage, title or
   source number (only the `{focus_n}` token in drilldown_named).
6. Nothing in the conversation is boilerplate (navigation, licence, table of contents, index).
7. Each `statement` is written in `conversation_language`.

## 3. Decide

* `keep` — every check holds.
* `fix` — the conversation is sound but a bounded repair makes it hold: rewrite a user text, replace / drop / add a
  fact, correct an excerpt, a `supersedes` list or a focus source. Write the WHOLE corrected record under `fixed`, in
  the author's schema (same plan, same types, fact ids `t<turn>f<k>`, excerpts copied CHARACTER FOR CHARACTER from the
  named passage, unique in it). The validator re-checks a fix; a fix that fails it counts as a drop.
* `drop` — not repairable within the plan. Give ONE reason class:
  `excerpt_not_proving` | `facts_off_turn` | `depends_on_specific_answer` | `wrong_type` | `self_contained_followup` |
  `bad_correction` | `language` | `answer_in_question` | `boilerplate` | `other`.

Apply the rules literally. Never improve a sound record for style.

## 4. Output (one JSON object per line, keys exactly as shown)

```json
{"unit_id": "cv-…", "decision": "keep"}
{"unit_id": "cv-…", "decision": "fix", "fix_class": "rewrite_user_text|fact_repair|excerpt_repair|correction_repair|focus_repair",
 "fixed": {"turns": […], "corrections": […]}}
{"unit_id": "cv-…", "decision": "drop", "reason_class": "depends_on_specific_answer"}
```

Hand back COUNTS ONLY: units received, records written, counts per decision class.
