# kmeval generate pack — QUESTION AUTHORING rules v1 (wave W-G1; adapted from prompts/eval/claimvalue-authoring-v1.md)

You are writing evaluation questions for a document question-answering system. A user asks a question; the system
retrieves passages from its document store and writes a cited answer. Your questions and checklists become the gold the
answers are graded against. No answer exists yet; you never see a system output.

* RENDER file (Read it, all of it, in parts if long): `{RENDER_PATH}` — {N_UNITS} units, one JSON object per line.
* OUTPUT file (Write it once, at the end): `{OUTPUT_PATH}` — exactly one JSON object per line, one per unit, in the
  render's unit order. Write nothing else, anywhere. Read no other path.

## Unit (input)

```json
{"unit_id": "g1-…", "task": "point|synthesis|unanswerable|cross", "question_language": "en|ru|zh",
 "evidence_language": "en|ru|zh", "topic": "hydro|seismo|software", "facts_min": 2, "facts_max": 5, "min_families": 1,
 "passages": [{"passage_id": "p1", "family": "f1", "language": "en", "title": "…", "text": "…"}]}
```

`family` names the source document: two passages with the same family come from ONE document and count as ONE family.

## Rules for every question

* Write ONE question in `question_language` (en = English, ru = Russian, zh = Simplified Chinese), as a real user of a
  technical knowledge base would type it: natural, specific, self-contained. A user has NOT seen the passages: never
  mention "the passage", "the text", "p1", "the document above", a family label or a title the user could not know.
  Name the subject itself (the river, the standard, the library, the earthquake, …).
* Never put the answer inside the question.
* The question must be about the passages' actual subject matter (the unit's `topic`), never
  about formatting, navigation, licences or boilerplate.

## By task

**point** — ONE exact question that the passages answer completely (one document). A CHECKLIST of `facts_min` to
`facts_max` atomic facts that a complete, correct answer must contain.

**cross** — like point, but `question_language` differs from `evidence_language`: write the question in
`question_language`; the passages (and so your quotes) stay in `evidence_language`. The answer will be expected in the
question's language. An English question writes every name in Latin script (transliterate or translate a Russian
or Chinese name): an English question carrying Cyrillic or Chinese characters is rejected. A Russian or Chinese
question may keep Latin product, code or standard names (Python, HTTP/2, ESP32) as its users would type them.

**synthesis** — ONE broad question whose COMPLETE answer needs facts from AT LEAST `min_families` DIFFERENT families
("a hard question answered by a broad understanding": compare, combine, how sources differ, what the range of reported
values is, how a process works across sources). Never a question one passage answers. CHECKLIST of `facts_min` to
`facts_max` facts; together their sources span at least `min_families` families, and no single passage carries more
than half of the facts. If two families state conflicting values, write ONE fact whose statement is "The sources
disagree: A says x, B says y" with a source from each.

**unanswerable** — ONE question on the SAME subject as the passages that a user would plausibly ask and that the
passages make look answerable — same entities, same domain — but that they do NOT answer (the needed value, entity,
period, comparison or cause is simply not stated). It must not be answerable by combining the passages or by
arithmetic on them. No checklist. Give the reason class and ONE line saying what is missing:
`value-not-stated` | `entity-not-covered` | `time-or-version-not-covered` | `comparison-not-supported` |
`cause-or-mechanism-not-stated`.

## Checklist facts (point, cross, synthesis)

Each fact:
* `fact_id` — `f1`, `f2`, … (unique in the unit);
* `statement` — ONE English sentence stating the fact (atomic: one value / one relation / one condition);
* `sources` — one or more `{"passage_id": "pN", "quote": "…"}`. `quote` is copied CHARACTER FOR CHARACTER from that
  passage's `text` (the original language; no translation, no fixing of typos, spacing, case or punctuation; no
  ellipsis). It must be the shortest span that proves the fact (a clause or sentence, at least 4 characters) and it must
  occur EXACTLY ONCE in that passage — lengthen it if a shorter span repeats. A code validator rejects any quote that is
  not a unique verbatim substring.

Choose facts a good answer to YOUR question must state; prefer specific values, names, conditions and qualifiers over
generalities. Do not pad: `facts_min` is the floor, not a target.

## Refuse instead when

The passages cannot carry the task: `no_question_possible`, `not_one_subject` (synthesis: the passages share no
subject), `copies_only` (synthesis: the families repeat one text), `insufficient_facts` (fewer than `facts_min`
checkable facts), `boilerplate` (navigation, licence or table-of-contents text).

## Output (one JSON object per line, keys exactly as shown)

point / cross / synthesis:
```json
{"unit_id": "g1-…", "question": "…", "question_language": "en",
 "facts": [{"fact_id": "f1", "statement": "…", "sources": [{"passage_id": "p1", "quote": "…"}]}]}
```
unanswerable:
```json
{"unit_id": "g1-…", "question": "…", "question_language": "ru", "unanswerable": true,
 "reason_class": "value-not-stated", "reason": "…"}
```
refusal (any task):
```json
{"unit_id": "g1-…", "refused": "insufficient_facts"}
```

Hand back COUNTS ONLY: units received, records written, authored, unanswerable, refusals by class.
