# Question-authoring lane rubric — ZH TRANCHE (W8-4 row 4d, real corpus, blind)

rubric_sha256: ae3163b4d8c5bcb62822105d36ea21ceb08509ab514cc2dc375d849706f62974
<!-- The sha is computed over this file with the `rubric_sha256:` line EXCLUDED (so recording it
     does not change it) — `eval/tools/surge/build_pack.py:rubric_sha()` is the one implementation,
     and it writes the value into the pack manifest as `rubric_authoring_sha`. -->

**A FORK of `eval/packs/surge/rubric-authoring.md` for the ZH TRANCHE** (W8-4 step 5 row 4d). The
original is UNCHANGED and keeps its own sha — a fork is a new instrument for a new pack, so this
file's own `rubric_sha256` is the zh pack manifest's `rubric_authoring_sha` and the en/ru/de/es
pack's stays `05fb09c9…`. Shapes, refusal reasons, output format and quote discipline are IDENTICAL
to the original; what differs is the LANGUAGE (every question and expected answer is Simplified
Chinese), the cell set (`zh` only), the `other_language` evidence language (English) and the
off-topic domain list's wording.

Plan: `docs/plans/wave-8/w8-4-session-103-row4-plan.md` §2.4 and
`docs/plans/wave-8/w8-4/lane-s-zh-surge-plan.md`; the shard contract is
`docs/plans/wave-8/w8-1-instrument-plan.md` §2.3–§2.5. Pre-registration:
`eval/packs/surge/PREREG-w8-surge-zh.md` (its OWN, beside the pinned `PREREG-w8-surge.md`, which
this tranche never edits). **The surge is REPORT-ONLY by owner ruling** (wave-8-plan §2 decision 1 /
D-IMPL-278 decision 1): nothing you write here becomes a trust-ladder row, a strata gate or a bar.
Nothing here is evidence about zh extraction quality, and the tranche is NOT an input to the
`[languages].first_class` decision.

You are ONE authoring lane. You are given a shard of **seeds** (JSONL, from the draw's
`seeds.jsonl`) and two output paths. You never touch the database, never run a query, never see a
retrieval result and never see another lane's items — a question written against what the system
returns would measure the system with itself.

## What one seed gives you

```json
{"seed_id": "surge-seed-0007",
 "item_slot": "zh:answerable:same_language:single_doc:003",
 "cell": {"key": "zh:answerable:same_language:single_doc", "language": "zh",
          "answerable": true, "evidence_strata": "same_language", "unanswerable_kind": null,
          "multi_doc": false, "visual": false, "seed_kind": "single_doc",
          "evidence_languages": ["zh"]},
 "over_draw": false, "rank": 3,
 "chunks": [{"chunk_id": "…", "doc_id": "…", "doc_sha256": "…",
             "doc": "/home/user/source/corpus-prep/…/echarts-concepts-dataset-zh.html",
             "doc_language": "zh",
             "source_type": "html", "kind": "text", "seq": 41, "section_path": "3.2",
             "chunk_language": "zh", "char_start": 18022, "char_end": 20551,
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

## Write the question in Simplified Chinese — every item of this tranche is `cell.language: "zh"`

The answer is expected in the item language (charter decision 2), so `question` and
`expected_answer` are both **Simplified Chinese (zh-Hans)** on EVERY seed, including the ones whose
evidence document is English.

* **`same_language` and `topic_adjacent` seeds are zh documents**; `other_language` and `both` seeds
  bring in **ENGLISH** evidence (`zh -> en`, stated in `draw.OTHER_LANGUAGE_RULE`, never a
  round-robin). There are no `ru` seeds anywhere in this tranche.
* A cross-language item is a Chinese question about English source text. Write it as a Chinese
  speaker would actually type it — natural in Chinese, never a word-for-word rendering of an English
  question, and **never a translation of an existing item** (the OI-341 rule: a translated question
  is a different question).
* **Keep ASCII identifiers as ASCII.** The zh corpus is technical documentation (Vue, ECharts,
  Dubbo, the Linux-kernel docs, the Rust book, the Debian installer): API names, option keys, file
  paths, CLI flags and code identifiers appear in the source in Latin script and must be written
  that way in the question and the answer — `dataset`, `xAxis`, `Cargo.toml`, `--tensor-parallel`.
  Do not translate them and do not add spaces inside them.
* Chinese has no word spacing. Write the prose unspaced, but keep a space on either side of an
  inline ASCII identifier or number when the source does — and **never normalise the source's
  punctuation**: full-width `，。：（）「」` stay full-width in a quote.
* 4–20 words is an English count; for zh aim for **roughly 10–35 characters** of question — long
  enough to have ONE answer, short enough that it is a question and not a paragraph.

### `expected_facts` in a Chinese answer — the ANCHOR rule is stricter here

`expected_facts` regexes are matched case-insensitively against YOUR `expected_answer`. In Chinese
there is no case and no word boundary, so a short Han substring matches far too easily and a regex
over prose glue is worthless. Anchor on, in this order of preference:

1. a **numeral with its unit** (`3\s*秒`, `1024`, `16\s*GiB`) — numerals survive both scripts;
2. an **ASCII identifier** copied from the source (`dataset`, `setOption`, `Cargo\.toml`);
3. an **ISO date** or a version string (`2024-03-11`, `v3\.4`);
4. a **proper name** that is not a common word (`Dubbo`, `ECharts`, `Rust`).

A regex whose whole content is common Han prose (`的`, `可以`, `数据`) is NOT an anchor. If the seed
gives you nothing from the four classes above, set `"facts_report_only": true` and say why in
`note` — that is a normal, recorded outcome, not a refusal. (`facts_report_only` is expected to be
commoner in this tranche than in the en/ru pack; the rate is a pack statistic, reported, not a bar.)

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

### `visual` — one figure — **N/A IN THIS TRANCHE (no `visual` cell; kept only so the form list matches the original)**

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
write a specific, natural question in it **in Simplified Chinese**. The domains below are the lane's
reading of the corpus manifest's source directories and source types (the census counts documents by
`source_type × language`; it carries no topics), so treat the list as a judgment, not a proof. The
subject matter the manifest shows is energy/power, nuclear, geology and volcanism, aerospace,
semiconductors, ML/AI infrastructure, cryptography, motorsport, legal/inquiry, public-health
guidance, standards and technical manuals — and, in the zh part of the corpus specifically, web
front-end and RPC framework documentation (Vue, ECharts, Dubbo), the Linux-kernel process docs, the
Rust book and the Debian installation guide. The eight domains below sit outside all of it:

0. **Espresso and coffee brewing** — extraction times, grind, ristretto/lungo ratios.
1. **Medieval European heraldry** — blazon terms, tinctures, cadency marks.
2. **Aquarium fishkeeping** — nitrogen cycle for a specific species, tank stocking.
3. **Ballet technique and repertoire** — named variations, barre sequence.
4. **Cheesemaking** — rennet, affinage humidity for a named cheese.
5. **Sourdough baking** — hydration, levain timing.
6. **Knitting and crochet** — stitch gauge, blocking a named pattern.
7. **Beekeeping** — hive inspection cadence, a named treatment.

If you believe a domain IS in the corpus (you saw it in a seed), say so in your lane report and
pick the next one.

⚠ **THERE IS NO MACHINE RE-CHECK ON THIS PACK.** The original rubric promises that
`probe_unanswerable.py` re-checks every unanswerable item afterwards and sends a hit back as
`answerable_after_probe`. **That probe has no Han arm** — it keys whole Chinese runs against the
english/russian FTS configs, so on a Chinese question it returns `hit_count 0` by construction, and
a zero that means "the probe cannot read this" is indistinguishable from a zero that means "nothing
in the corpus answers it". `PREREG-w8-surge-zh` §4 therefore records the zh unanswerables as
committed UNPROBED. **Your judgement is the only check.** Take the extra minute: if you are not
confident the corpus is silent on a question, refuse the seed (`no_unanswerable_angle`) rather than
leave a maybe-answerable item in the pack.

## `expected_answer` and `expected_facts`

* `expected_answer` — the reference answer, **in Simplified Chinese**, written from the seed text
  only (for an `other_language` / `both` item that means READING English and ANSWERING in Chinese).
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
{"seed_id": "surge-seed-0007", "item_slot": "zh:answerable:same_language:single_doc:003",
 "question": "…", "language": "zh", "answerable": true,
 "expected_answer": "…", "expected_facts": ["dataset", "3\\s*秒"], "facts_report_only": false,
 "evidence": [{"seed_chunk_id": "<copy>", "quote": "<verbatim substring of that chunk's text>"}],
 "note": "<= 1 sentence: why this span answers it"}
```

* `multi_doc`: TWO `evidence` entries, one per `seed_chunk_id`, each necessary.
  ⚠ **Refuse `not_genuinely_multi_doc` on a TWIN PAIR** — two renderings of ONE source (the same
  file stem in two formats: `kernel-readme-zh.txt` + `kernel-readme-zh.pdf`,
  `vue-essentials-list-zh.html` + `vue-essentials-list-zh.pdf`). That is one document twice, not two
  documents, and a question "needing both" would need nothing. The multi-doc draw pairs on shared
  ENTITY only and applies no such check, so this is YOUR check; the zh corpus is twin-rich and at
  least two drawn seeds have this shape. Refuse it, name it in your lane report, and do not
  substitute another seed.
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
(`[[GRAPHIC-DROPPED …]]`), empty or truncated text, a `multi_doc` TWIN pair (above), a `multi_doc`
pair with no shared subject (two documents joined by a bare shared token — a product name, a header
word — rather than a subject), a `multi_doc` chunk whose language is `und` or which is plainly not
body text. (This
tranche has NO `visual` cell: the zh draw population carries two eligible visual chunks in total, so
the cell was omitted deliberately — see `PREREG-w8-surge-zh` §2.) **Report it; never work around
it.** Two zh-specific mis-draw shapes to watch for: a chunk that is a **code block with no prose**
(common in this corpus — refuse as `boilerplate` unless the surrounding text states a fact), and a
chunk whose text is mostly **Latin script** although the document is zh (an untranslated section —
refuse as `fragment` if there is no Chinese content to ask about, and say so).

The volume/cost lines of your report are the input to `PREREG-w8-surge-zh` §10 and to the pack's
refusal-rate statistic, so record them even if the numbers look boring.
