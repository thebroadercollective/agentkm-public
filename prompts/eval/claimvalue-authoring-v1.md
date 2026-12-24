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
