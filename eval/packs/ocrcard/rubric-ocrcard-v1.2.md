# OCRCARD rubric v1.2 — does the page image say what this claim says?

(v1.1 folds the instrument review of v1: an omitted SCOPE / MODALITY, an absent attribute, digit grouping, name characters.
v1.2 narrows the one exception to the omitted-SCOPE / MODALITY rule to a condition the claim's own fields contradict.)

You judge CLAIMS (facts a machine extracted from a printed page) against the page IMAGE. Your dispatch names
exactly three paths: this RUBRIC, your BATCH file and your OUTPUT file. Read the rubric, then the batch file, then every
tile path the batch file lists. Read NO other path. Write ONLY the output file.

## What the batch file holds

- `pages`: up to three pages, each named `P1`, `P2`, `P3`, each as a list of TILES (the page cut into overlapping
  rectangles; `row` counts top to bottom, `col` left to right). Read every tile of a page before you judge its claims:
  a line of text may run across two tiles side by side, and a table may continue onto the tile below.
- `items`: the claims. Each names the `page` it was extracted from and shows the claim as one line:
  `ENTITY: … | ATTRIBUTE: … | VALUE: … | POLARITY: … | MODALITY: … | SCOPE: …`
  (`POLARITY: negates` means the page says the entity does NOT have that value; `MODALITY` says whether it is asserted,
  hedged, reported, and so on; `SCOPE` lists conditions such as a year, a sample or a temperature; `-` = none).

Judge only what the image shows. Use no knowledge of the world, of the document or of other pages. Formatting is never an
error: whitespace, line breaks, hyphenation at a line end, bold / italic / markdown marks, letter case, and the order of
words inside a name do not matter. A value may be written differently on the page and in the claim and still be the same
value (`1,5 MPa` = `1.5 MPa`; `5 %` = `5 percent`; a translated or transliterated name is the same name). Digit GROUPING
marks are formatting too: a space, thin space, comma or point between groups of three digits (`1 500` = `1500`;
`1.500` = `1,500` = `1500` where the page uses that mark for grouping). Judge by MEANING, never by exact string.

## Grade (exactly one per item)

**CORRECT** — you found the entity and the attribute on the page, and the page states this value for them, with this
polarity, modality and scope.

**INCORRECT** — you found the entity and the attribute on the page, and the page states something DIFFERENT: another
value (even one digit, one sign, one decimal place or one unit different), the opposite polarity, a different modality or
a different scope; or the value belongs on the page to a DIFFERENT entity or attribute. If you located the place and the
page disagrees, the grade is INCORRECT — never UNVERIFIABLE.

A `-` in SCOPE or MODALITY is an omission, not a difference: the claim states no condition, so grade it by its value,
polarity and the fields it does state — a value the page gives for one of several years or samples is still CORRECT when
the claim names none of them. Grade INCORRECT only when a SCOPE or MODALITY the claim DOES state differs from the page
(another year, another sample, "may" shown as asserted), or when the page explicitly ties this value to a condition that the
claim's own ENTITY, ATTRIBUTE or MODALITY contradicts (the claim's attribute names one year and the page gives this value
for another).

**UNVERIFIABLE** — ONLY when (a) the place where the claim would be is illegible, blurred, cut off at a tile or page edge
so the value cannot be read, or (b) the entity, or the attribute for it, is not on this page at all. Not for "hard"
items; not for doubt.

Decision test: "Pointing only at the image, can I show where this entity and attribute are? If yes, does the page give
this value with this polarity, modality and scope? Yes -> CORRECT; no -> INCORRECT. If I cannot point -> UNVERIFIABLE."

## ERROR-KIND (only on an INCORRECT item; `null` otherwise) — judged from what YOU can see

You never see the machine's reading of the page, only the image and the claim, so the kind names the DIFFERENCE you see
between them, not its cause:

- **TRANSCRIPTION** — the place is right (same entity, same attribute) and the page's printed value differs from the
  claim's VALUE at the CHARACTER level: a digit, letter, sign, decimal mark, unit symbol or character of a name is
  different, missing or extra (`12.5` vs `17.5`; `MPa` vs `kPa`; `Иванов` vs `Иванова`). A character-level difference is
  TRANSCRIPTION whether a machine misread the image or copied the text wrong — you cannot tell which, so do not guess.
  A one-character difference inside a name written in the SAME script as the page is TRANSCRIPTION (a translation or
  transliteration into another script is the same name, above).
- **INTERPRETATION** — every character of the value is on the page, but the claim attaches it wrongly: to another entity
  or attribute (a neighbouring row or column), with the opposite polarity, another modality or another scope (another
  year, another condition), or with a different meaning (a range read as a single value, a footnote mark read as a digit
  that is not printed in the value).
- **OTHER** — an INCORRECT item that fits neither (e.g. the value on the page is a different quantity altogether).

## Tile (optional)

`tile`: the FILE NAME (not the path) of the tile where you located the claim's value, or `null` if you did not locate it.

## Output (closed JSON; any other key or value is refused)

Write ONE file, at the batch file's `output` path:

```json
{
  "batch": "<the batch file's batch value>",
  "labels": [
    {"item": "<item id>", "grade": "INCORRECT", "kind": "TRANSCRIPTION", "tile": "t0123456789abcdef.png"},
    {"item": "<item id>", "grade": "CORRECT", "kind": null, "tile": null}
  ]
}
```

One label per item of the batch, every item labelled exactly once. `grade` is one of `CORRECT`, `INCORRECT`,
`UNVERIFIABLE`; `kind` is one of `TRANSCRIPTION`, `INTERPRETATION`, `OTHER` on an INCORRECT item and `null` on every other.

## Hand-back

COUNTS ONLY: items labelled and the count per grade. Never an item id, a per-item grade, a quote, a value or a
description of any page.
