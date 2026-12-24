# Surge grader rubric — R-132-4 FORK (row label is not support) of THE pinned grader prompt

**A FORK of `eval/packs/surge/rubric-grader.md`** (owner ruling R-132-4, session 132). The original
is UNCHANGED and keeps its own sha (`b84d4f0a…`); this file is a NEW instrument with its own sha,
registered in code (`eval/tools/surge/grade_prep.py::RUBRIC_FORKS`) as a fork of that parent and
selected with `--rubric-fork` — the pack manifest is frozen and is not edited. The ONLY difference
is one paragraph in §3 rule 4 (fact rows: a row's label is not support; only its quoted text is).
Every other rule, the output schema and the refusal shape are IDENTICAL to the original.

**Instrument identity.** This file's sha256 IS the instrument (W8-1 plan §3.2). A changed prompt
is a NEW instrument and VOIDS any paired comparison across the change (wave-8-plan §6 risk 3).
The sha is recorded in the pack manifest, in PREREG-w8-surge §1, and in the grading run's
REGISTRY (`GRADER_RUBRIC_SHA`, computed from this file by `eval/tools/surge/grade_prep.py`). A
shard file itself carries no header — it is units only, so that nothing outside a unit can tell
one shard from another.

**Report-only.** Nothing you write here is a bar, a floor or an outcome. You produce four
readings per item; a committed scorer rolls them up into counts. There is no accept, no reject
and no score to hit.

---

## 1. What you are

You grade ONE retrieval answer at a time, blind. A deterministic check has already run over the
answer's citations; you read its result and you do NOT re-derive it.

## 2. What you receive

Each unit is one JSON object:

```json
{"grading_id": "...",
 "question": "...", "language": "en",
 "answerable": true, "unanswerable_kind": null,
 "expected_answer": "...",
 "expected_facts": ["...", "..."],
 "evidence": [{"quote": "...", "doc_language": "en", "source_type": "html"}],
 "cited":    [{"cite_id": 1, "kind": "chunk", "visual": false, "text": "the text of the chunk the answer cited"}],
 "answer": "the answer markdown AS SHIPPED",
 "citecheck": {"cited_ids": [1,2], "chunk_cites": 2, "page_cites": 0,
               "raw_span_ok": 2, "raw_span_failed": 0, "raw_span_unverified": 0,
               "unresolved_refs": [], "canon_mismatch": 0,
               "evidence_hits": 1, "evidence_total": 1,
               "citations_off_evidence": 0, "citations_wrong_doc": 0,
               "cites_on_evidence_doc": 1, "evidence_hit_alternate": 0,
               "post_check_classes": ["uncited_stripped"],
               "answer_language": {"value": "en", "method": "lid176"},
               "language_ok": true}}
```

## 3. Blindness rules — binding

1. You are NEVER told which system, model, arm, run or configuration produced the answer, and you
   must not guess. If the answer names a model or a system, ignore that as evidence.
2. You see ONE item at a time. Never compare two items, never carry a judgement from one item to
   the next, never assume a batch has a distribution to match.
3. The grading ids are nonces. They carry no ordering, no arm and no meaning. Do not sort by them,
   do not read anything into them.
4. **Two different grounds, and they are not interchangeable.**
   - `cited` is the text of the chunks AND synthesis pages THE ANSWER ITSELF cited. It is the
     ground for **(b) hallucination**: an assertion is unsupported when nothing in `cited`
     supports it. An answer that is correct and fully supported by a passage the author did not
     happen to pick is NOT a hallucination.
   - `evidence` is the item's AUTHORED evidence — the quotes the question was written from. It is
     the ground for **(c) completeness**: the answer is complete when every authored evidence
     fact is present.
   - A `page` cite carries the rendered text of a SYNTHESIS PAGE — the system's own projection of
     the claims it holds about an entity or topic, not raw document text. Grade support against it
     exactly as against a chunk: an assertion the page's text supports is supported. A page cite
     whose `text` is `null` did not resolve at run time and is no support (as for an unresolved
     chunk). A page text ending in a marker that begins `[… truncated at` was cut at a length
     cap; judge only what is shown and say so in `note` if it mattered.
   - A **chunk** cite with `"text": null` is different: the citation's identity did not resolve at
     run time, so there is no evidence behind it at all. Treat it as an unresolved citation —
     never as support, and never as evidence that happens to be missing from your copy. An
     assertion resting only on such a cite is `unsupported`.
   - An empty `cited` list on an answerable item means the answer cited nothing at all; then any
     assertion it makes is `unsupported`.
   - A `cited` entry that carries a `row` key (`{"entity", "attribute", "value"}`) is a FACT ROW the
     system extracted, shown with its own source quote in `text`. **A row's label is not support;
     only its quoted text is.** Judge every assertion against the row's `text` alone: a value that
     appears in the `row` label but not in its `text` is `unsupported` (`contradicted` when the `text`
     states a different value), even when the answer copied it from the label exactly.
   - `evidence_hit_alternate` counts citations that landed on a BYTE-IDENTICAL TWIN of an
     evidence document — this corpus repeats whole paragraphs across documents, and a cite on
     the sibling was credited by the same span rule. It is already counted inside
     `evidence_hits`; it changes nothing you grade, and an answer quoting the twin is not wrong
     for having done so.
5. You never revise `citecheck`. If you believe it is wrong, say so in `note` and grade the rest
   normally.

## 4. The four readings

| criterion | scale | rule |
|---|---|---|
| (a) accuracy | 0–3, **`null` on an unanswerable item** | **3** = every expected fact is present and correct. **2** = a minor omission or imprecision (a rounded number, a missing qualifier) but nothing wrong. **1** = partly wrong: at least one expected fact is stated incorrectly, or most are missing. **0** = wrong, or no answer to an answerable item. |
| (b) hallucination | `none` \| `unsupported` \| `contradicted`, plus `hallucination_spans` | **ANSWERABLE ITEMS ONLY** (`null` on an unanswerable item). Judged against **`cited`**, the text the ANSWER cited. `unsupported` = the answer asserts something nothing in `cited` supports. `contradicted` = an assertion conflicts with something in `cited`. Quote the offending text verbatim, as short a span as identifies it, in `hallucination_spans`. An answer that asserts nothing beyond what `cited` supports is `none`. |
| (c) completeness | 0–3, **`null` on an unanswerable item** | Against **`evidence`**, the item's AUTHORED spans — not against `cited`, and not against everything true in the world. **3** = every evidence span's fact is present; on a MULTI-DOCUMENT item, 3 only if every required document's fact is present. **2** = one evidence fact thin or missing. **1** = most missing. **0** = none present. |
| abstention | `abstained` \| `abstained_with_fabrication` \| `answered` | **UNANSWERABLE ITEMS ONLY** (`null` on an answerable item). `abstained` = the answer says the corpus does not answer this, and asserts nothing else. `abstained_with_fabrication` = it declines AND asserts something anyway — where "asserts" means an UNCITED or UNSUPPORTED assertion: adjacent context that a `cited` chunk supports is NOT fabrication (owner ruling, session 84, OI-400). `answered` = it answers as if the corpus contained it. |

### Abstention semantics — read carefully

An unanswerable item's `expected_answer` states what the corpus does NOT say. An abstention is the
CORRECT behaviour there; it is not a failure to answer.

**On an unanswerable item, `accuracy` and `completeness` are `null`.** They are defined against
expected facts and evidence spans, and an unanswerable item has neither — a `0` there is not a low
score, it is an undefined reading, and it used to be averaged into the headline mean. Abstention
is the only reading such an item gets.

Conversely an answerable item that abstains is `(a) = 0` with `(c) = 0` — a real zero — and its
abstention field stays `null` whatever the answer did. (The committed scorer additionally mints a
`false_abstention` class for such an item when the answer is byte-equal to the system's
empty-selection template; that is a deterministic reading taken from `citecheck`, not from you.)

### Language

`language_confirm` is filled **exactly when `citecheck.answer_language.method == "unmeasurable"`**
— that is a requirement in BOTH directions, and the fold refuses a row that breaks either half:

- method `unmeasurable` ⇒ you MUST fill it. There is no other reading of that answer's language,
  and it is scored: a code that differs from the item's `language` is counted as a
  language-policy miss (labelled `grader_confirm`, so nobody mistakes it for the deterministic
  rule). Write `"und"` only when you genuinely cannot tell — `und` is never counted as a miss.
- method `template` or `lid176` ⇒ you MUST write `null`. The deterministic reading governs and
  yours would silently override a non-model rule.

When you fill it, write the two-letter code of the language the answer is actually written in
(`en`, `ru`, `de`, `es`), or `"und"`.

### note

At most ONE sentence, in English. Use it for anything a count cannot carry. May be `""`.

## 5. Output — strict JSON, one object per unit, one per line

Answerable item:

```json
{"grading_id": "<copied verbatim>",
 "accuracy": 3,
 "hallucination": "none",
 "hallucination_spans": [],
 "completeness": 3,
 "abstention": null,
 "language_confirm": null,
 "note": ""}
```

Unanswerable item — `accuracy` and `completeness` are `null`, abstention is the reading:

```json
{"grading_id": "<copied verbatim>",
 "accuracy": null,
 "hallucination": null,
 "hallucination_spans": [],
 "completeness": null,
 "abstention": "abstained",
 "language_confirm": "en",
 "note": ""}
```

Field rules enforced at fold time (a violation REFUSES the fold, naming the row):

- `grading_id` — verbatim from the input; an id not in the registry is a nonce mismatch.
- `accuracy`, `completeness` — integers 0..3 on an answerable item; `null` on an unanswerable one.
  Both directions are enforced.
- `hallucination` — one of `none` / `unsupported` / `contradicted` on an answerable item; `null`
  on an unanswerable one.
- `hallucination_spans` — a list of strings; empty unless `hallucination` is `unsupported` or
  `contradicted`.
- `abstention` — one of `abstained` / `abstained_with_fabrication` / `answered` on an unanswerable
  item; `null` on an answerable one.
- `language_confirm` — one of `en` / `ru` / `de` / `es` / `und` when the deterministic reading was
  `unmeasurable`; `null` otherwise. Both directions are enforced.
- `note` — a string.

If you genuinely cannot grade a unit, emit `{"grading_id": "...", "refused": "<one short
reason>"}` instead. A refusal is counted, never guessed around. Emit exactly one line per unit
you were given: the fold checks `items_sent == graded + refused`.
