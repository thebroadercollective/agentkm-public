# Synthetic ja / ko / zh language fixtures (E9 B1 Task 6)

**Synthetic. Fable-authored 2026-09-02 (session 65). NOT corpus content, NOT ingested.**

Every paragraph in these six files was written for this directory in an engineering register
(chillers, feedwater pumps, pressure vessels, piping specs, vibration limits, insulation
resistance). Nothing here is copied, translated or paraphrased from any document in `km`, from
`/srv/km/`, or from any external source, so NFR-1 / OI-15 do not apply and the files are
committed. The numbers in them are invented; they describe no real machine.

## Why they exist

T-5 (the `paragraphs --old-active/--new-active` leg) has to demonstrate that activating `zh`
cannot relabel Japanese or Korean text as Chinese — the halt rule — and that the ONE class of
paragraph the activation *does* move is the one the plan pre-registered. The corpus cannot
serve as that substrate on its own: it holds no Chinese prose and only a handful of Japanese
citation lines. E8 §A9's ten "other-language documents" are unsourced — `eval/other-lang/docs/`
does not exist — so the substrate is built here instead.

Run the leg over them with:

```bash
PYTHONPATH=src:eval/tools python eval/tools/lang_identity_check.py paragraphs \
  --canon-dir /srv/km/derived/canon --extra-dir eval/lang-fixtures/synthetic \
  --old-active en,ru --new-active en,ru,zh --itemise-changed
```

## The files, and what each one is for

| file | role | measured |
|---|---|---|
| `zh.txt` | ordinary Chinese technical prose, 8 paragraphs of 60–200 chars | `dominant_script` = **han 1.000**; raw lid.176 label `zh` @ 0.98; 496 Han letters |
| `zh-short-lines.txt` | 10 confident Chinese lines, every one UNDER 30 characters — the R3 class | `dominant_script` = **han 1.000**; raw `zh` @ 0.96; 132 Han letters; 13–15 chars per line |
| `zh-en-mixed.txt` | bilingual zh/en lines: both scripts carry real technical content | `dominant_script` = latin 0.745 by CHARACTER; **word-unit shares han 0.61 / latin 0.39** (both > 0.3, which is the criterion that matters — `script_unit_shares` is what R5 reads) |
| `ja.txt` | Japanese, including two kanji-heavy lines with almost no kana (the R5a veto's edge) | `dominant_script` = **han 0.647**, other (kana) 0.353; raw `ja` @ 1.00; 299 Han letters |
| `ko.txt` | Korean, hangul prose with Han technical terms in parentheses | `dominant_script` = **other 0.945** (hangul), han 0.055; raw `ko` @ 1.00; 24 Han letters |
| `zh-labelled-en.txt` | Han-dominant-by-intent technical text made dense with Latin designators and English acronyms, so lid.176 does NOT call it `zh` | `dominant_script` = latin 0.933, han 0.070; raw label **`en` @ 0.23** (below the R1 confidence bar) |

Measured on 2026-09-02 with `km.common.lang.dominant_script` / `script_shares` /
`script_unit_shares` and `models/lid.176.bin`.

`zh-labelled-en.txt` is the m-8 fixture, and what it proves is a NEGATIVE: R5's laundering rule
is keyed on `UNIQUE_SCRIPT_OWNER`, which is the KNOWN set, **not** the active set. So a paragraph
whose Han would be re-attributed to `zh` is re-attributed identically before and after the
activation, and a paragraph lid.176 calls `en` (or abstains on) stays exactly where it was.
Activating a language cannot move these paragraphs, and the leg reports zero changes in this
file rather than an argument that there should be none.

## Executed result (session 65, this directory alone)

```
T5  files                 : 6 canon + 0 extra
T5  paragraphs            : 55
T5  label_changes         : 10   {'expected_r3': 10}
T5  ja_ko_to_zh           : 0   (HALT if != 0)
T5  doc_label_changes     : 1 (0 unexplained — the gated count)
T5  changes_by_transition : {'und->zh': 10}
VERDICT: PASS
```

All ten changes are the ten short lines of `zh-short-lines.txt` (`und -> zh`, raw `zh`,
confidence 0.78–0.99, 12–14 Han letters each): class (i), R3's junk bar and nothing else.
`ja.txt`, `ko.txt`, `zh.txt`, `zh-en-mixed.txt` and `zh-labelled-en.txt` produce **no** label
change at all — `zh.txt`'s paragraphs are already `zh` before the flip (R5's Han re-attribution
is active-set independent), and the ja/ko paragraphs are labelled `ja`/`ko` on both sides.

Per-file paragraph labels under each active set (measured, same run):

```
ja.txt              old={'ja': 9}   new={'ja': 9}
ko.txt              old={'ko': 9}   new={'ko': 9}
zh.txt              old={'zh': 9}   new={'zh': 9}
zh-en-mixed.txt     old={'zh': 9}   new={'zh': 9}
zh-labelled-en.txt  old={'und': 9}  new={'und': 9}
zh-short-lines.txt  old={'und': 10} new={'zh': 10}
```

`zh-labelled-en.txt` reads `und` on BOTH sides: lid.176's top label is `en` at 0.23, under the
R1 confidence bar, so the paragraph abstains — and it abstains identically after the flip,
which is the negative the fixture is here to carry.

The one document-label change is `zh-short-lines.txt` moving `und -> zh`: a file consisting
ONLY of short Chinese lines has every paragraph promoted by class (i), so its document label
follows by construction. The leg marks it `explained` and does not gate on it; a document-label
change on a file with no expected paragraph change fails the leg.
