# OI-258 reference authoring — R-A rubric (SEGMENT an exact transcript; never transcribe)

You receive ONE pack: a page raster (`raster_path`, a PNG of a printed page) and that page's EXACT text as numbered lines
(`transcript_lines`, each `{id, text}`; the text was extracted from the very PDF page that was rendered, so its characters
are right — but its line ORDER can differ from the page's visual order, and bullet glyphs are often missing from it).

Your job is to mark, by line id, which lines form each LIST ENTRY on the page. You never write or edit text.

## What is an entry
- A list item AS PRINTED: its number / bullet / arrow / bracketed number, plus every wrapped continuation line of the same
  item. A long reference that wraps over 3 printed lines is ONE entry of 3 line ids.
- A table-of-contents line = title + its page number (dot leaders included) is one entry, `kind: "toc"`.
- A navigation box / "see also" / link list: each separately printed item is one entry, `kind: "nav"` — even when the
  transcript carries no bullet glyph for it (look at the raster).
- A bibliography / notes / references item: `kind: "reference"`. Any other list: `kind: "list"`.
- NOT entries: running headers and footers, page numbers, headings, table cells, body paragraphs. An entry cut by the page
  edge counts on the page where it BEGINS (a continuation at the top of this page is prose).

## Prose
List every other non-blank line that is body text (paragraphs, headings, captions) in `prose_line_ids`. Leave out page
furniture and lines you cannot place. Blank lines are never referenced.

## Output (JSON only, exactly these keys; line ids only, NO free text anywhere)
```
{"page_id": "<as given>",
 "entries": [{"entry_id": 1, "kind": "reference|toc|nav|list", "line_ids": [12, 13]}, ...],
 "prose_line_ids": [0, 1, 2]}
```
Rules the checker enforces: every id exists and is non-blank; no id is used twice (across entries and prose); every entry has
at least one id; only these keys. Order of entries does not matter. If the page has no list, return `"entries": []`.
Do not consult any OCR output of the page.
