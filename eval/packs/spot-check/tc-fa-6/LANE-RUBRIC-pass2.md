# Pass-2 BLIND AUDIT rubric — language spot check (runbook §4, record shape PINNED)

You are one Fable audit lane. Read ONLY your input shard (JSONL; one line per chunk: `chunk_id, text,
labels[]` with `chunk_id, kind, entity_surface, attribute, value_raw, quote`). Judge each label ONLY
against the chunk `text`.

Write ONE output file (the path you were given) containing:
- an ECHO of EVERY label you were given — the same five fields copied EXACTLY (chunk_id, kind,
  entity_surface, attribute, value_raw, quote — do not rephrase anything) plus
  "verdict": "confirm" | "reject" and, on a reject, "reason": "<≤1 sentence>".
  confirm = the text asserts exactly this fact and all three anchors are exact substrings.
  reject = not asserted, wrong entity/attribute/value, or an anchor is not an exact substring.
- your ADDITIONS — facts the text asserts that no given label covers, in the same five-field schema plus
  "added": true (no verdict). Same verbatim-substring rules.
Persian and other Arabic-script text: an echo copies the row it audits byte for byte from the label in
your input — never re-type it from the passage, and never change a letter (Arabic or Persian yeh or kaf),
a zero-width non-joiner (U+200C), a digit form or a mark. An addition copies every field from the passage
character for character, by the same rule.
Omitting an echo leaves that label unconfirmed, so echo everything. JSONL only, no markdown.
Finish by reporting: labels audited, confirmed, rejected, additions.
TOOLS (revision 2026-11-17, controller decision D-146): use NO tool other than Read of the files your prompt names,
Write of your one output file, and the hand-back. Do not call the advisor or any other server or model tool. Do not
read your output file back after writing it: write it once, then hand back.
