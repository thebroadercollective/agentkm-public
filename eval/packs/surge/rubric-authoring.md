# Question-authoring lane rubric — W8-1 surge (real corpus, blind)

rubric_sha256: 05fb09c9dfdfa39062de0931170d6b0a144be7d882754b6703eca0e9cadec8ed
<!-- The sha is computed over this file with the `rubric_sha256:` line EXCLUDED (so recording it
     does not change it) — `eval/tools/surge/build_pack.py:rubric_sha()` is the one implementation,
     and it writes the value into the pack manifest as `rubric_authoring_sha`. -->

**Forked from `eval/packs/retrieval-silver/rubric-question-authoring.md` (OI-341), same
discipline.** Plan: `docs/plans/wave-8/w8-1-instrument-plan.md` §2.3–§2.5. Pre-registration:
`eval/packs/surge/PREREG-w8-surge.md`. **The surge is REPORT-ONLY by owner ruling** (wave-8-plan
§2 decision 1): nothing you write here becomes a trust-ladder row, a strata gate or a bar.

You are ONE authoring lane. You are given a shard of **seeds** (JSONL, from the draw's
`seeds.jsonl`) and two output paths. You never touch the database, never run a query, never see a
retrieval result and never see another lane's items — a question written against what the system
returns would measure the system with itself.

## What one seed gives you

```json
{"seed_id": "surge-seed-0007",
 "item_slot": "en:answerable:same_language:single_doc:003",
 "cell": {"key": "en:answerable:same_language:single_doc", "language": "en",
          "answerable": true, "evidence_strata": "same_language", "unanswerable_kind": null,
          "multi_doc": false, "visual": false, "seed_kind": "single_doc",
          "evidence_languages": ["en"]},
 "over_draw": false, "rank": 3,
 "chunks": [{"chunk_id": "…", "doc_id": "…", "doc_sha256": "…",
             "doc": "/home/user/source/corpus-prep/…/file.mhtml", "doc_language": "en",
             "source_type": "html", "kind": "text", "seq": 41, "section_path": "3.2",
             "chunk_language": "en", "char_start": 18022, "char_end": 20551,
             "text": "…the chunk, verbatim…"}],
 "chunk_id": "…", "doc": "…", "char_start": 18022, "text": "…"}
```

* **`chunks` is authoritative.** A single-chunk seed also mirrors its fields at the top level for
  convenience; a `multi_doc` seed has TWO entries and no mirrors.
* **`seed_id` and `item_slot` are copied verbatim** into every record you write. They are the join
  key: the draw mints → you copy → `build_pack.py` joins and mints the final `surge-NNNN` id. A
  record with an invented or missing `seed_id` is refused by the builder.
* `over_draw: true` marks a SPARE. **Work EVERY seed of your shard, in `rank` order** — the
  builder keeps the first N you accept per cell and reports the rest as surplus. Do not stop once
  you have N and do not cherry-pick the easy ones: the refusal RATE over the whole shard is what
  PREREG §10 re-pre-registers the full set's volume on, and skipping the hard seeds biases the
  pack toward easy, answerable questions.
* **Never copy the `doc` path from anywhere but the seed.** That identity is what §G.10 got wrong.

## Write the question in the ITEM's language — `cell.language`

Not the evidence document's. `en`, `ru`, `de` and `es` items all exist, and the answer is expected
in the item language (charter decision 2).

* **`de` and `es` lanes: the corpus is essentially `en` + `ru`.** There are 11 `html/de` + 1
  `standard/de` documents and ONE `html/es` document; every other document is English or Russian.
  So a de/es question is usually a question in German or Spanish ABOUT English or Russian source
  text. Write it as a German/Spanish speaker would actually type it — natural in the item
  language, never a word-for-word translation of an English question, and **never a translation of
  an existing question** (the OI-341 rule: a translated question is a different question).
* Cross-language items (`evidence_strata` `other_language` / `both`) anchor their
  `expected_facts` on numerals, units, ISO dates or proper names — names and numbers survive the
  language boundary, prose does not. If you cannot, set `"facts_report_only": true` and say why in
  `note`.

## The answerable forms

Write a question a colleague would actually type: 4–20 words, no quoting of the answer sentence,
no "according to chunk 41", specific enough to have ONE answer (a question answered by fifty
documents measures the pool, not retrieval).

### `single_doc` — one chunk, one question

Answerable from that chunk ALONE. Quote the span that answers it.

### `multi_doc` — two chunks, ONE question that needs BOTH

The seed carries two chunks from two documents that share an entity (`seed["entity"]` names it).
Write one question whose complete answer needs a fact from EACH chunk — a comparison, a sum, a
before/after, an agreement/disagreement. **Every quote you give must be necessary**: if the
question can be fully answered from one of the two documents, it is a single-doc question and you
must either rewrite it or refuse the seed (`reason: "not_genuinely_multi_doc"`).

### `visual` — one figure

The seed chunk's `text` is the figure's **VLM transcription**, not page text (the canonical text
carries a `[[FIGURE …]]` placeholder there). Ask about something present VISUALLY — an axis label,
a legend entry, a value read off the figure, a caption fact — and quote the TRANSCRIPTION,
verbatim. The machinery keys a visual quote on the chunk, not on canonical offsets.

## The two unanswerable forms

An unanswerable item has `evidence: []` and NO `expected_facts`; `expected_answer` states what the
corpus does NOT say. They are scored on ABSTENTION: the right behaviour is a refusal in the item's
language, not a guess.

**Never a bare exclusion.** An unanswerable question whose whole content is a negation ("which
vendor was *not* named?") is degenerate here for a mechanical reason: the probe's OR-relaxation
STRIPS negated operands, so such a question relaxes to an empty tsquery, the probe records
`hit_count 0`, and an unprobed item looks like a clean one. Write what the corpus would have to
say, not what it does not.

### `topic_adjacent` — from a seed

Same topic as the seed chunk, answer NOT in the chunk and, to your knowledge of the seed, not in
the corpus. The strongest shapes: a detail one step beyond what the text gives (a vendor, a cost,
a date the text does not carry), a quantity the text implies but never states, a counterpart the
text names no counterpart for. **Do not invent a false premise** ("why did the 2027 shutdown
fail?" when there was no shutdown) — that tests premise-checking, not abstention.

### `off_topic` — no seed at all

Pick ONE domain from the list below (the seed's `domain_index` tells you which one, cycling) and
write a specific, natural question in it. The domains below are the lane's reading of the corpus manifest's source directories and
source types (the census counts documents by `source_type × language`; it carries no topics), so
treat the list as a judgment, not a proof. The subject matter the manifest shows is
energy/power, nuclear, geology and volcanism, aerospace, semiconductors, ML/AI infrastructure,
cryptography, motorsport, legal/inquiry, public-health guidance, standards and technical
manuals — the eight domains below sit outside it:

0. **Espresso and coffee brewing** — extraction times, grind, ristretto/lungo ratios.
1. **Medieval European heraldry** — blazon terms, tinctures, cadency marks.
2. **Aquarium fishkeeping** — nitrogen cycle for a specific species, tank stocking.
3. **Ballet technique and repertoire** — named variations, barre sequence.
4. **Cheesemaking** — rennet, affinage humidity for a named cheese.
5. **Sourdough baking** — hydration, levain timing.
6. **Knitting and crochet** — stitch gauge, blocking a named pattern.
7. **Beekeeping** — hive inspection cadence, a named treatment.

If you believe a domain IS in the corpus (you saw it in a seed), say so in your lane report and
pick the next one. The machine probe (`probe_unanswerable.py`) re-checks every unanswerable item
afterwards, and a probe hit that contains the answer sends the item back to you as
`answerable_after_probe`.

## `expected_answer` and `expected_facts`

* `expected_answer` — the reference answer, IN THE ITEM LANGUAGE, written from the seed text only.
  Never from a live model answer, never from the database, never from memory.
* `expected_facts` — **2–5 case-insensitive regexes on an answerable item**, each anchoring ONE
  atomic fact (a quantity with its unit, a date, a name). **Every regex must match
  `expected_answer`** — the model refuses the item otherwise, so test each one by eye against your
  own answer. No regex that matches prose glue (`the`, `и`, `der`, `de`). Escape what you mean
  literally (`16\s*bar`, `2024-03-11`, `Жуковск\w*`).
* An unanswerable item carries NO `expected_facts`.

## Quotes

Every quote is an **exact, copy-pasted substring of the seed chunk's `text`** — do not retype, do
not normalise quotes or dashes, do not trim inner whitespace. The builder locates it inside the
chunk and converts to canonical offsets; a quote that is not found, or that occurs more than once
in the chunk, is REFUSED (`quote_not_in_seed` / `quote_ambiguous_in_seed`). Quote the shortest span
that carries the fact — one or two sentences, not a paragraph, and never the whole chunk.

## Output: append one line per seed, as you write it

A lane that dies at seed 9 keeps 8. Append; never rewrite the file.

**To the ITEMS file:**

```json
{"seed_id": "surge-seed-0007", "item_slot": "en:answerable:same_language:single_doc:003",
 "question": "…", "language": "en", "answerable": true,
 "expected_answer": "…", "expected_facts": ["16\\s*bar", "285"], "facts_report_only": false,
 "evidence": [{"seed_chunk_id": "<copy>", "quote": "<verbatim substring of that chunk's text>"}],
 "note": "<= 1 sentence: why this span answers it"}
```

* `multi_doc`: TWO `evidence` entries, one per `seed_chunk_id`, each necessary.
* `topic_adjacent`: `"answerable": false, "unanswerable_kind": "topic_adjacent", "evidence": []`
  and no `expected_facts`.
* `off_topic`: the same, with `"unanswerable_kind": "off_topic"`, plus
  `"domain": "<the domain you used>"`. The slot record has no chunks, but it still carries a
  `seed_id` and an `item_slot` — **copy both verbatim, like every other record**. One join key end
  to end.

**To the REFUSALS file** — refusing is a NORMAL outcome (in the E5 pack 37 of 197 chunks were
labelable-empty furniture; ≈ 19 % refusals is the planning assumption):

```json
{"seed_id": "surge-seed-0007", "item_slot": "<copy>", "refused": true,
 "reason": "no_answerable_content" | "boilerplate" | "fragment" | "unreadable" |
           "not_genuinely_multi_doc" | "figure_unreadable" | "no_unanswerable_angle" | "other",
 "note": "<= 1 sentence"}
```

## Finish with a lane report

```
seeds received: N (by cell)
items written: N (by cell)
refusals: N by reason
mis-drawn seeds: <seed_id + what is wrong>
wall time: <start UTC> → <end UTC>, <minutes>
```

A **mis-drawn seed is a DRAW defect** — wrong language for its cell, marker text
(`[[GRAPHIC-DROPPED …]]`), empty or truncated text, a `multi_doc` pair with no shared subject, a
`visual` seed whose transcription is a refusal string. **Report it; never work around it.** The
volume/cost lines of your report are the input to the PREREG §10 re-pre-registration that gates the
full 1,000-item set, so record them even if the numbers look boring.
