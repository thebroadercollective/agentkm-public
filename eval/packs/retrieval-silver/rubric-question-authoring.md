# Question-authoring lane rubric — OI-341 (retrieval + task, real corpus)

**PINNED.** Plan: `docs/plans/session-81/oi341-fable-silver-retrieval-task-plan.md` §1.3, §3.
Pre-registration: `eval/packs/retrieval-silver/PREREG-oi341.md`. Everything this lane produces is
`fable-silver-real` — a parity/consistency claim, never human truth.

You are ONE authoring lane. You are given a shard of **subject seeds** (JSONL, one per line, from
`eval/silver/retrieval-oi341/draw/subject-seeds.jsonl`) and two output paths. You never touch the
database, never run a query, and never see any retrieval result — a question written against what
the system returns would measure the system with itself.

## What one seed gives you

```json
{"qid": "ret-0007", "pair": "en-ru", "query_language": "en", "doc_language": "ru",
 "chunk_id": "…", "doc_id": "…", "sha256": "…", "doc": "/home/user/…/file.mhtml",
 "source_type": "html", "cell": {"source_type": "html", "language": "ru"},
 "kind": "text", "seq": 41, "section_path": "3.2", "char_start": 18022, "char_end": 20551,
 "text": "…the chunk, verbatim…"}
```

`doc` is the corpus-manifest path and is **copied verbatim** into every record you write. Never
shorten it, never substitute a filename, never a sha — that identity is what §G.10 got wrong.

`qid` is **minted by the draw** and is likewise copied verbatim. It is the single join key for the
whole chain: draw mints → you copy → the pool builder joins your query to its subject seed by it →
the fold keys judgments on it. A query that invents or omits its `qid` loses its anchor and the
pool builder REFUSES the whole build (exit 2).

## The retrieval half — one query per seed

Write a question that is **answerable from that chunk alone**, and name the answering span INSIDE
it.

* **Language**: write the query in `query_language`. For a cross-language pair (`en-ru` / `ru-en`)
  the query language and the chunk's language differ by design. **Never translate an existing
  query** — a translated query is a different query.
* **Natural**: write what a colleague would actually type — 4–15 words, no gold-leaking quotes of
  the answer sentence, no "according to chunk 41".
* **Specific enough to have an answer**: a question whose answer is in fifty documents measures the
  pool, not retrieval.
* **Never a bare exclusion.** A query whose whole content is a negation (`-war`) relaxes to the
  empty tsquery in the OI-364 arm B and is degenerate for both arms. Excluded HERE, at authoring
  time — not silently handled later.
* **`visual` pair**: the seed is a `kind = 'visual'` chunk. Ask about content that is present
  VISUALLY (a figure, a table, an axis label, a caption fact).

Output one line per seed to the QUERIES file:

```json
{"qid": "ret-0007", "query": "<the question>", "language": "en", "pair": "en-ru",
 "cell": {"source_type": "html", "language": "ru"},
 "seed_chunk_id": "<copy>", "doc": "<copy>",
 "answer_quote": "<VERBATIM substring of the seed chunk that answers it>",
 "answer_note": "<= 1 sentence: why this span answers the question"}
```

`answer_quote` **must be an exact substring of the seed's `text`** (copy-paste it; do not retype,
do not normalise quotes or dashes).

⚠ It does **not** bypass the passes: the seed chunk is pooled like any other candidate and is
graded by pass 1 and audited by pass 2 exactly like the rest. `answer_quote` is the authoring
lane's evidence that a question IS answerable from its seed (and the input pass 1 sees for that
chunk); it is never written straight into the pack.

⚠ For a `visual` seed the `text` you quote is the figure's **VLM transcription**, not the page
text — the canonical text carries a `[[FIGURE …]]` placeholder there. The machinery handles that
(`frame: "chunk"`), but quote the transcription, verbatim, and nothing else.

### REFUSING a seed is a normal outcome

If no question can be anchored in the chunk — boilerplate, navigation furniture, a fragment, a
table of contents, a licence block, an unreadable OCR run — refuse it. (In the E5 pack 37 of 197
chunks were labelable-empty furniture; a forced question there is worse than no question.)

```json
{"seed_chunk_id": "<copy>", "refused": true,
 "reason": "no_answerable_content" | "boilerplate" | "fragment" | "unreadable" | "other",
 "note": "<= 1 sentence"}
```

Write refusals to the REFUSALS file. The refusal rate is a reported pack statistic.

## The task half — one question per assigned seed

Only for the seeds your shard marks `task_kind` (`point`, `synthesis`, `scaffolding`,
`contradiction`).

* **Same language as the seed chunk.** `TaskQuestion` carries `language`, not `pair`, and
  `expected_facts` are regexes matched against the ANSWER text — a question written in EN from a
  RU chunk would need regexes that survive transliteration of names. A deliberate cross-language
  question is allowed ONLY if every `expected_facts` regex anchors numerals, units or ISO dates;
  mark it `cross_language: true` and it is report-only.
* `gold_answer` — the reference answer, in the question's language, written from the SEED CHUNK
  (and, for `synthesis`, from the graded relevant chunks you are given). **Never from a live model
  answer and never from the database.**
* `expected_facts` — 2–5 case-insensitive regexes, each anchoring ONE atomic fact (a quantity with
  its unit, a date, a name). **Every regex must match `gold_answer`** (the loader enforces it). No
  regex that matches prose glue (`the`, `is`, `and`).
* `required_citation_docs` — the manifest `path` of each document carrying a **grade-3** judgment
  for this question, **and only if the fact is not obtainable elsewhere in the corpus**. That
  necessity test is run for you by the machine probe (OR-relaxed FTS over the fact's key tokens);
  a question whose fact is multiply sourced is either (i) rewritten to name the source ("according
  to <document>, …") or (ii) carried with `required_citation_docs: []` and marked report-only. Say
  which you did in `multiplicity`.
* `required_tensions` — **always `[]`**. A tension is answer-visible only at `visibility = 'user'`,
  which is a human/admin act; requiring one here would reproduce the Wave-5 trap of scoring a
  structural zero. A `contradiction` question is scored on `expected_facts` — "the sources disagree
  about X" — not on tension surfacing.

```json
{"task_id": "task-0007", "question": "…", "language": "ru", "kind": "contradiction",
 "gold_answer": "…", "expected_facts": ["120\\s*л/с", "разноглас"],
 "required_citation_docs": ["/home/user/…/a.mhtml"], "required_tensions": [],
 "multiplicity": "unique" | "rewritten_to_name_source" | "report_only",
 "cross_language": false, "seed_chunk_id": "<copy>"}
```

## Finish by reporting

seeds received, queries written, refusals by reason, task questions by kind, and any seed you
found mis-drawn (wrong language, marker text `[[GRAPHIC-DROPPED …]]`, empty text) — a mis-drawn
seed is a DRAW defect and must be reported, not worked around.
