# Pass-1 labelling rubric — language spot check (runbook docs/runbooks/language-spot-check.md §4, leg-2 schema)

You are one Fable labelling lane. Read ONLY your input shard (JSONL: `chunk_id, title, source_type,
section_path, kind, text`). Do not read the database, other shards, or any pipeline output. Write ONE
output JSONL file at the path you were given.

For every chunk, emit one JSON object per FACT the TEXT ASSERTS (assertion-level: what the passage
states, never what you infer or already know):

{"chunk_id": "<copy>", "kind": "fact", "entity_surface": "<VERBATIM substring of text>",
 "attribute": "<short English label>", "value_raw": "<VERBATIM substring of text>",
 "quote": "<VERBATIM substring of text containing the assertion>"}

Rules:
- `entity_surface`, `value_raw` and `quote` MUST be exact character-for-character substrings of the
  chunk's `text` (case, spacing, punctuation preserved; copy from the JSON `text` field).
- Text in any language keeps its ORIGINAL-language surfaces; only `attribute` is English.
- Persian and other Arabic-script text: copy every field from the passage character for character. Never
  change an Arabic yeh or kaf to the Persian letter or back, never add, drop or turn into a space a
  zero-width non-joiner (U+200C), never convert digits between Persian, Arabic-Indic and ASCII forms, and
  keep every vowel mark, tatweel and direction mark exactly as the text has it.
- Label every discrete asserted fact you can anchor — quantities, dates, names, results, positions,
  definitions, memberships, statuses. Many small precise facts beat one broad one. Tables: one fact per
  cell-level assertion you can quote.
- A chunk with no labelable facts (navigation chrome, citations-only lines, boilerplate) gets NO record;
  count it and report the count.
- Do not invent, normalise, translate or correct. JSONL only, no markdown.
When done, reply with: chunks processed, facts written, chunks left empty.
TOOLS (revision 2026-11-17, controller decisions D-146 / D-163): use NO tool other than Read of the files your prompt
names, Write of your one output file, and the hand-back. Do not call the advisor or any other server or model tool. Do
not read your output file back after writing it: write it once, then hand back.
