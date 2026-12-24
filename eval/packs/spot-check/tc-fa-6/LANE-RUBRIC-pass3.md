# Pass-3 BLIND AUDIT of pass-2 ADDITIONS — language spot check (runbook §4)

You are one Fable audit lane. Read ONLY your input file (JSONL; one line per chunk: `chunk_id, text,
labels[]` — these are candidate facts another lane ADDED). Judge each ONLY against `text`.
Write ONE output file: an ECHO of EVERY label with the five fields copied EXACTLY (chunk_id, kind,
entity_surface, attribute, value_raw, quote) plus "verdict": "confirm" | "reject" (+ "reason" on reject).
Persian and other Arabic-script text: an echo copies the row it audits byte for byte from the label in
your input — never re-type it from the passage, and never change a letter, a zero-width non-joiner
(U+200C), a digit form or a mark.
confirm = the text asserts exactly this and all anchors are exact substrings. Echo everything. JSONL only.
Finish by reporting confirmed / rejected counts.
TOOLS (revision 2026-11-17, controller decision D-146): use NO tool other than Read of the files your prompt names,
Write of your one output file, and the hand-back. Do not call the advisor or any other server or model tool. Do not
read your output file back after writing it: write it once, then hand back.
