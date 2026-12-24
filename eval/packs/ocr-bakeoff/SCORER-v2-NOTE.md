# The v2 OCR-silver canonicaliser — what the NEXT pre-registration must name (OI-435)

**Status: report-only.** This note is deliberately OUTSIDE `PREREG-oi11.md`, which is PINNED
(tag `oi11-pin-bakeoff`, expect records under `eval/packs/ocr-bakeoff/pin/`). PREREG-oi11's
readings stand exactly as pinned; nothing here re-scores them, and
`eval/tools/ocr_silver_score.py` is byte-identical to the file the pin verifier compares.

## Why there is a v2

OI-435, read from the FROZEN W8-4 step-3 logs by the lane-A round-2 reviewer
(`eval/reports/session-98/w8-4/step3/reviews/lane-A-round2-verify.md` + `probes-d.txt`): the
pinned canonicaliser (`ocr_silver_align.canonicalize`) strips `- `/`* `/`1. ` list markers
but KEEPS a `•` glyph, and folds no quote form. On page `3839fe12162f-0005` that alone moved
the CER from 0.0034 to 0.0101 with **zero recognition errors**, and moved the 17-page median
of `rep-p2-light` across the pre-registered 1.4 ratio bar. A criterion whose reading is more
sensitive to the emitter's markdown dialect than to what the engine recognised is the shape
the construct-validity rule refuses.

## What the next PREREG must name and pin

| what | value |
|---|---|
| entry point | `eval/tools/ocr_silver_score_v2.py` (`score_page_v2`) |
| canonicaliser | `eval/tools/ocr_silver_canon_v2.py` (`canonical_text_v2` + `prepare_silver`) |
| rule id | `ocr-silver-canon-v2` |
| rule content sha | `ocr_silver_canon_v2.rule_sha256()` — **`349c18e284722ba5c77618c6eec9a52443c17f2a127fc9bc29fc18a46a9ca14b`** at the OI-435 landing |
| entry-point file sha256 | `31be41a4faa771de4fc3b2ab3b1da28962c25d4eae6cf02cb6214d66611ef09a` |
| canonicaliser file sha256 | `d64ac51d4626d529b162c335328b1c9ebb1d967a519912d0800e988569688421` |

`rule_sha256()` is taken over the MAPPING (the bullet-glyph set, the quote map, both
exclusion lists, the marker-position definition, the silver-side statement) **and** the
sha256 of the two pinned base files it layers on, so it moves if either the delta or the base
moves. It does **not** cover the v2 code itself — the regex anchoring and the clause order
live there — so pinning the two FILE shas alongside it is MANDATORY, not optional (round-1
NOTE N4).
`python eval/tools/ocr_silver_score_v2.py rule` prints all of it.

## The rule in one table

| class | folded / stripped | deliberately NOT |
|---|---|---|
| list markers — **BOTH sides**, at any MARKER position (string start or preceded by whitespace, followed by one space/tab) | `•‣∙▪▫○●◦`, removed with the space after them | `—`, `–`, `·`; a glyph with no whitespace before it or no space after it |
| quote / apostrophe (1 char for 1 char, BOTH sides) | `‘’‚‛ʼ` → `'`, `“”„‟` → `"` | `«»‹›` (a real RU quote form, identical in silver and all three arms), `′″´` (unit symbols), `` ` `` (v1's emphasis clause already removes it from both sides) |

**The marker rule is symmetric, and it must be** (round-1 MAJOR F1). v1's clause 3b strips
`- `/`* `/`1. ` at LINE START only, so a silver resolved from a `•`-list page keeps every
`• ` inside its one collapsed line — `eval/silver/ocr-fable-ru` has two such silvers,
`e3b8d244699c-0011` (30 markers, one of the frozen 17) and `46a34c747281-0007` (43). A
one-sided strip charged 2 characters per bullet to the arm that transcribed them CORRECTLY
(executed: perfect OCR of `-0011` scored 0 under v1 and 60 under the one-sided rule; 0 under
the symmetric one). Because the silver strip is not length-preserving, `prepare_silver`
REMAPS `uncertain_spans` through the deletion's own offset table; the quote fold is 1:1 and
moves nothing. Each record carries `canon_v2_bullet_markers` = the marker count of both sides.

**Consequence the next PREREG must state:** under v2 the PRESENCE of any whitespace-delimited
bullet glyph is not scored — and the rule cannot tell a LIST marker from a running-text
SEPARATOR (`Москва • Казань`), so on a pack where separator bullets occur a dropped separator is
forgiven and one misread as `·` is over-charged (round-2 MINOR G4). No instance on this pack: all
73 glyphs in the 58 silvers are in marker position and all 73 are in the two LIST silvers. That is already true of v1 for `- ` (against a silver whose markers its own
canonicalisation removed, emitting and dropping the marker both score 0); v2 stops the GLYPH
dialect being the exception that ranks a DROP better than a correct transcription. The list
item's TEXT is fully scored, so a dropped or hallucinated ITEM is still visible.

**Serial use only.** `canonicaliser_override` rebinds a module global of the pinned scorer —
scoped and exception-safe, not thread-safe. A threaded harness must not interleave v1 and v2.

Known incomplete, conservative (never forgives): a glyph with no whitespace before it, e.g.
after an HTML `<br>` inside a table cell, is not in marker position and survives — 4 of
`E3-rep-p2-light-rep1`'s in-cell bullets on `e3b8d244699c-0011` are stripped and the rest are
kept.

## Demonstration (D-IMPL-191)

`eval/reports/session-100/oi435/lane-c/` — v1 vs v2 over the frozen C2 candidate leg and the
two frozen incumbent replicate legs, every figure by key, plus the glyph census the
inclusions and exclusions were decided from. **Those v2 numbers are a next-PREREG instrument
demonstration, report-only.**
