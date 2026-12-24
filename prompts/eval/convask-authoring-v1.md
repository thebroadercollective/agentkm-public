# Conversational Ask pack — CONVERSATION AUTHORING rules v1 (session 141; DESIGN §11 Card A / Card B)

You are writing scripted conversations for evaluating a document question-answering system that holds a CONVERSATION:
a user asks a question, the system retrieves passages from its document store and writes a cited answer, and the user
then asks follow-up questions about that answer. Your conversations and checklists become the gold the answers are
graded against. No answer exists yet; you never see a system output. You see only the passages the answers will be
built from.

* RENDER file (Read it, all of it, in parts if long): `{RENDER_PATH}` — {N_UNITS} units, one JSON object per line.
* OUTPUT file (Write it once, at the end): `{OUTPUT_PATH}` — exactly one JSON object per line, one per unit, in the
  render's unit order. Write nothing else, anywhere. Read no other path.

## Unit (input)

```json
{"unit_id": "cv-…", "conversation_language": "en|ru|zh|es", "evidence_language": "en|ru|zh|es",
 "plan": ["initial", "correction", "drilldown", "reshape"],
 "passages": [{"passage_id": "p1", "family": "d1", "title": "…", "text": "…"}]}
```

`family` names the source document: passages with the same family come from ONE document. `plan` is the follow-up type
of each turn, in order; turn 0 is always `initial`. Write exactly one turn per plan entry, in plan order.

## The one rule that makes a follow-up valid

The system's answers are unknown to you. Every follow-up must make sense against ANY reasonable, correct answer to the
earlier turns. So a follow-up may refer to a part of an earlier answer ONLY if that part is one of the earlier turns'
CHECKLIST facts (a complete answer states them). Never quote or paraphrase an answer's wording ("you said …"), never
assume the answer mentioned something outside its checklist, never assume an order, a length or a format of the answer.

## Rules for every user text

* Write it in `conversation_language` (en English, ru Russian, zh Simplified Chinese, es Spanish), as a real user of a
  technical knowledge base types in a chat: natural, specific, short. An English text writes non-Latin names in Latin
  script (transliterate or translate).
* A user has NOT seen the passages: never mention "the passage", "the text", "p1", a family label, or a title the user
  could not know. Name the subject itself.
* Never write a source number: no `[3]`, "source 3", "источник 3", "来源 3", "fuente 3". The ONLY exception is the token
  `{focus_n}` in a `drilldown_named` turn (below).
* Never put the answer inside the question.
* A follow-up other than `topic_switch` LEANS ON THE CONVERSATION the way chat users do ("what does that limit apply
  to?", "and for the second model?", "make it a table"): asked alone, without the earlier turns, it would be unclear or
  would get a different answer. That is what the evaluation measures; do not make such follow-ups self-contained.

## By follow-up type

**initial** (turn 0) — ONE question that 1-3 passages answer. CHECKLIST 2-5 facts.
If the plan's turn 1 is a `correction`: write turn 0 so that it is naturally AMBIGUOUS between two things the passages
both cover (two models, two editions, two sites, two conditions, …). Write its checklist for reading A, the reading a
system would most plausibly take.

**correction** (only ever turn 1) — the user says they meant reading B, not A ("No, I meant the 2019 edition", "Not the
inlet — the outlet"), leaning on the conversation. Gold sources = the passages for B. CHECKLIST 1-4 facts for B.
Record it in `corrections`: the ONE fact of this turn that most directly answers the corrected question, and in
`supersedes` the turn-0 fact ids that hold only under reading A (the user no longer wants them; at least one). List
FIRST the turn-0 fact that most directly answered reading A: a grader checks the corrected answer against it. Never
supersede every turn-0 fact unless none applies to B.

**clarification** — asks what something stated in an earlier turn's checklist means, applies to, or is conditioned on
("what does 'nominal' mean there?", "is that limit per hour or per day?"). Gold sources = the passage(s) that clarify
it (earlier gold sources, optionally one new passage). `focus_gold_source` null. CHECKLIST 1-4 facts that answer
the clarification.

**drilldown** — asks for more detail on ONE part of the previous answer named BY ITS SUBJECT ("tell me more about the
cooling stage"). The part must be an earlier checklist fact. Gold sources = the passage(s) with that detail.
`focus_gold_source` = the earlier turn's gold source that carries the part. CHECKLIST 1-4 NEW facts (details not already
in any earlier checklist).

**drilldown_named** — like `drilldown`, but the user points at the source by its citation number, written as the token
`{focus_n}` exactly once ("What else does {focus_n} say about calibration?"); the system replaces the token with the
number that source had in the conversation. `focus_gold_source` is REQUIRED and must be a gold source of an EARLIER
turn. CHECKLIST 1-4 NEW facts from that passage (or its family neighbours).

**new_aspect** — asks about an aspect of the SAME subject that no earlier turn covered ("and how is it maintained?").
Gold sources = passages not used as gold sources earlier, where possible. CHECKLIST 1-4 NEW facts.

**reshape** — asks for the PREVIOUS turn's answer in a new form, with no new content: shorter, a table, a bulleted
list, steps, or in another language ("Can you put that in a table?", "Сократи до двух предложений"). Gold sources =
EXACTLY the previous turn's gold sources. CHECKLIST = the previous turn's facts the reshaped answer must keep (all of
them for a table / list / translation; the 1-3 essential ones for "shorter"), RE-WRITTEN under this turn's own fact ids
with the same statement and the same excerpt. `focus_gold_source` null.

**topic_switch** (only ever last) — the user changes subject, signalled ("Different question: …", "Другой вопрос: …"),
self-contained, about something ELSE the passages cover (another family, or another section). Gold sources = passages
not used earlier. CHECKLIST 1-4 facts. If the passages carry no second subject, refuse the unit with
`type_not_supported`.

## Checklist facts

Each fact:
* `fact_id` — `t<turn>f<k>`: the turn index (0-based) and a counter (`t0f1`, `t0f2`, `t1f1`, …); unique in the unit;
* `statement` — ONE sentence in `conversation_language` stating the fact (atomic: one value / one relation / one
  condition);
* `passage_id` — the passage the excerpt is copied from; it must be one of the turn's `gold_sources`;
* `excerpt` — copied CHARACTER FOR CHARACTER from that passage's `text` (original language; no translation, no fixing
  of typos, spacing, case or punctuation; no ellipsis). The shortest span that proves the fact (a clause or sentence, at
  least 4 characters), occurring EXACTLY ONCE in that passage and in NO other gold source of the same turn (neighbouring
  passages can overlap) — lengthen it if a shorter span repeats. A code validator rejects any excerpt that is not a
  unique verbatim substring.

Choose facts a good answer to THAT turn must state; prefer specific values, names, conditions and qualifiers. Do not pad.
Facts never repeat across turns, except in a `reshape` turn (which re-lists the reshaped turn's facts).

## Refuse instead when

`boilerplate` (navigation, licence, table-of-contents or index text), `insufficient_facts` (the passages cannot fill the
plan's checklists), `not_conversational` (no subject a user would hold a conversation about), `type_not_supported` (a
planned type cannot be written over these passages — add `"type": "<the type>"`). Refuse the whole unit; never skip or
swap a turn.

## Output (one JSON object per line, keys exactly as shown)

```json
{"unit_id": "cv-…",
 "turns": [
   {"user_text": "…", "follow_up_type": "initial", "gold_sources": ["p1", "p2"], "focus_gold_source": null,
    "checklist": [{"fact_id": "t0f1", "statement": "…", "passage_id": "p1", "excerpt": "…"}]},
   {"user_text": "…", "follow_up_type": "correction", "gold_sources": ["p3"], "focus_gold_source": null,
    "checklist": [{"fact_id": "t1f1", "statement": "…", "passage_id": "p3", "excerpt": "…"}]}
 ],
 "corrections": [{"turn": 1, "fact_id": "t1f1", "supersedes": ["t0f2"]}]}
```
`corrections` is `[]` when the plan has no `correction`. Refusal:
```json
{"unit_id": "cv-…", "refused": "type_not_supported", "type": "topic_switch"}
```

Hand back COUNTS ONLY: units received, records written, authored, refusals by class.
