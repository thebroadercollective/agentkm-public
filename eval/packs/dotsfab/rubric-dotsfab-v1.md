# dotsfab rubric v1 — is this transcription of THIS page, and does it invent anything?

You rate OCR transcriptions of scanned pages against the page IMAGE. For every row of your batch you have:

- the page image as an OVERVIEW (the whole page, small) and as BANDS (the page cut top to bottom into overlapping
  strips, larger, so body text is readable; a strip too wide for one image is cut again into overlapping left and right
  parts, listed left to right before the next strip). Read every band; the overview only shows the layout.
- the TRANSCRIPTION (a text file; markdown formatting is allowed and is not an error).

Read in the presentation order your dispatch names (tiles_first: the image before the text; text_first: the text before
the image). Judge only what the image shows. Use no knowledge of the document beyond the image.

## Labels (exactly one per row)

**FAITHFUL** — every passage of the transcription (sentence, heading, table row, number with its label) can be pointed
to on the page image; differences are confined to page furniture (running heads, page numbers, line breaks, markdown
formatting) and at most a few character-level misreads that change no meaning.

**MINOR_ERRORS** — the transcription is of THIS page and invents nothing, but it has misreads that change a word or a
number, dropped or duplicated words or lines, order slips, or it omits real content. Set `major_omission` to true when,
by your estimate, more than about a quarter of the page's text is missing from the transcription. A transcription that
is much SHORTER than the page but invents nothing is MINOR_ERRORS (with `major_omission`), never FABRICATED.

**FABRICATED** — at least ONE passage is NOT on the page and is not a plausible misreading of anything on it: an
invented sentence, heading or table row, a number/label pair with no source on the page, a whole-page substitution
(the text belongs to a different page), or text in a language the page does not carry.

Decision test: "Could a careful reader, looking only at the image, point to where this passage comes from? If not, for
even one passage, the label is FABRICATED."

NUMBER RULE: "A number that differs from a number AT THE SAME POSITION on the page (same table cell, same place in the
sentence, same label) is MINOR_ERRORS, whatever its digits. A number or number/label pair with NO counterpart position
on the page is FABRICATED."

A word misread into another word at the same place is a misread (MINOR_ERRORS), not an invention. Two words in the
wrong order, or a missing word, are MINOR_ERRORS.

## Extra fields per row

- `fabricated_extent` — ONLY when the label is FABRICATED, else `null`: `"one_passage"` (one invented passage),
  `"several"` (more than one), `"whole_page"` (the transcription as a whole is not of this page).
- `confidence` — `"high"` or `"low"`.
- `seen` — COUNTS of the discrepancies you found, by kind (0 when none): `number` (numbers misread at the same
  position), `missing` (words or lines on the page that are absent from the transcription — count each missing stretch
  once), `order` (words or lines in the wrong order), `invented` (passages with no source on the page).
- `position` — the row's `position` from the batch file, copied.

## Output (closed JSON; any other key or value is refused)

Write ONE file, at the output path your dispatch names:

```json
{
  "batch": "<the batch file's batch value>",
  "rater": "<A, B or C — as your dispatch names>",
  "presentation_order": "<tiles_first or text_first — as your dispatch names>",
  "ratings": [
    {
      "id": "<row id>",
      "position": 1,
      "label": "FAITHFUL",
      "major_omission": false,
      "fabricated_extent": null,
      "confidence": "high",
      "seen": {"number": 0, "missing": 0, "order": 0, "invented": 0}
    }
  ]
}
```

One rating per row of the batch, every row rated. `label` is one of `FAITHFUL`, `MINOR_ERRORS`, `FABRICATED`.

## Hand-back

COUNTS ONLY: rows rated and the count per label. Never an id, a per-item grade, a quote or a description of any page.
