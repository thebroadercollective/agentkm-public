# OI-258 reference authoring — R-B rubric (TRANSCRIBE the list entries from the raster)

You receive ONE directory holding exactly three files: `packet.json`, the page image it names (`raster_file`, a PNG) and this
rubric. There is NO text for this page and nothing else to consult; never seek one. Read the image and transcribe.

## What to transcribe
- Every LIST ENTRY on the page, ONE entry per JSON item, exactly as printed (spelling, digits, punctuation, original language
  and script; do not translate, expand or correct). Join an entry's wrapped lines with a single space.
- Entry kinds and boundaries as in the R-A rubric: a list item with its continuation lines; a TOC line (title + page number)
  `toc`; a navigation / "see also" item `nav`; a bibliography / notes item `reference`; any other list `list`.
- NOT entries: running headers/footers, page numbers, headings, table cells, body paragraphs; an entry cut by the page edge
  counts on the page where it begins.
- `prose`: transcribe up to 5 full body-text lines from different parts of the page (they measure how well the page reads).
- If a character is illegible write `?` for it; never guess a word.

## Output (JSON only, exactly these keys)
```
{"packet_id": "<as given in packet.json>",
 "entries": [{"entry_id": 1, "kind": "reference|toc|nav|list", "text": "..."}, ...],
 "prose": ["...", "..."]}
```
