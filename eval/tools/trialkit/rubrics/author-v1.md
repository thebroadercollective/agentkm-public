# Claim-layer value pack — AUTHORING rubric v1 (lane CV, OI-537; PLAN rev 1.2 §A.2)

Its sha256 is recorded in every authored record. You are writing ONE broad question and its checklist from raw source
passages. No answer exists yet; you never see a system output, a fact table, a page or a contradiction record.

## Input

```json
{"seed_id": "...", "stratum": "C|R", "question_language": "en|ru",
 "passages": [{"passage_id": "p1", "family": "fam:…", "doc_sha256": "…", "char_start": 0, "language": "en",
               "title": "…", "text": "…"}]}
```

`family` groups translation copies and scan twins of one work: facts from two passages of ONE family count as ONE family.

## Write

1. ONE question in `question_language` whose COMPLETE answer needs facts from AT LEAST THREE DIFFERENT families. A
   "hard question answered by a broad understanding" — comparison, synthesis, how sources differ, what the range of
   reported values is, what changed across sources. Never a question one passage answers.
2. A CHECKLIST of 3–8 atomic facts. Each fact:
   * `statement` — one English sentence;
   * `sources` — one or more `{passage_id, quote}` where `quote` is copied VERBATIM from that passage's `text` (it is
     verified character for character against the source; do not fix typos, spacing or punctuation);
   * `disagreement: true` when two families state conflicting values — then the statement is "The sources disagree: A
     says x, B says y".
   No single passage may carry more than half of the facts. You MAY include facts that no structured extraction would
   hold (qualifiers, conditions, context) — completeness is defined by the sources.
3. Or REFUSE with one class: `no_broad_question`, `not_one_subject`, `copies_only`, `insufficient_facts`.

## Output (one JSON object)

```json
{"seed_id": "...", "question": "...", "language": "en",
 "facts": [{"fact_id": "f1", "statement": "...", "disagreement": false,
            "sources": [{"passage_id": "p1", "quote": "..."}]}]}
```
or `{"seed_id": "...", "refused": "no_broad_question"}`. Nothing else.

---

# TRIAL TRANCHE T — AUTHOR ADDENDUM v1 (CARD-TRIAL 2.4; this addendum governs where it and the rubric above differ)

You author ONE seed at a time for the trial tranche T. Each input seed carries `class`: `entity` or `broad`.

1. LANGUAGE. Every question is written in ENGLISH (`question_language` is always `en`). Write a proper name in Latin
   letters (transliterate it). Quotes stay in the passage's own language, copied verbatim.
2. THE TWO CLASSES.
   * `entity`: the passages come from ONE document. Choose the ONE named thing (a person, organisation, place, work,
     product, event, law, or a concept with a proper name) the passages say most about, with evidence in two or more
     of its passages. Write one question ABOUT that thing whose complete answer needs facts from TWO OR MORE passages:
     its properties, everything about it, a list, its relations, or its history. Never a question one passage answers.
     The checklist's facts must cite AT LEAST TWO different passages. (The rubric's three-family floor does NOT apply.)
   * `broad`: the rubric above applies unchanged: a complete answer needs facts from AT LEAST THREE different families.
3. SHAPE. One tag: for `entity` one of `properties`, `everything`, `list`, `relations`, `history`; for `broad` one of
   `comparison`, `synthesis`, `differences`, `range`, `change`.
4. SUBJECT AND SPELLINGS. `subject`: the named thing (entity) or the subject (broad), in English. `spellings`: 1 to 6
   search terms for it, in this order. List each spelling in its DICTIONARY form FIRST (a Russian name or word: the
   nominative singular, an adjective-type surname in its masculine nominative; a Farsi or Arabic word: without a
   joined suffix, article or attached preposition). A dictionary form the passages do not show is listed with
   `"proposed": true` (it is not copied from them); a form the passages show is listed verbatim, in its own script,
   with `"proposed": false`, after the dictionary form (a dictionary form the passages show is listed once, first,
   with `"proposed": false`). You may then add other-language or other-script forms the
   passages do not show, with `"proposed": true`. The search finds the inflected forms of a dictionary form, not of
   an inflected one, and keeps the first 6 terms in your order. Each term at least 3 characters (2 for a Chinese
   term). No generic words.
5. CHECKLIST. 4 to 10 facts (this replaces the rubric's 3-8). Each fact carries `"core": true` when a complete answer
   must state it, `false` when it is an extra detail; at least 4 facts are core. Each quote is ONE contiguous stretch
   of one passage's `text`, 20 to 600 characters long, copied verbatim.
6. REFUSAL CLASSES (this closed set replaces the rubric's): `no_named_thing`, `one_passage_answers`, `not_one_subject`,
   `insufficient_facts`, `copies_only`, `no_broad_question`, `boilerplate` (the passages are site chrome, a reference
   list or navigation, not content).
7. OUTPUT, one JSON object per seed, one per line, in the input's order (this replaces the rubric's Output section):

```json
{"seed_id": "...", "class": "entity", "question": "...", "language": "en", "shape": "history",
 "subject": "...", "spellings": [{"term": "...", "proposed": false}],
 "facts": [{"fact_id": "f1", "statement": "...", "core": true, "disagreement": false,
            "sources": [{"passage_id": "p1", "quote": "..."}]}]}
```
or `{"seed_id": "...", "refused": "no_named_thing"}`. Nothing else.
