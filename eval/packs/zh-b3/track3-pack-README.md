# E9 B6 track 3 — the zh extraction pack

> ⚠ **PROMOTED 2026-09-22 (session 103, W8-4 step 5 row 4a).** `passages-zh.jsonl` now sits at
> `eval/gold/extraction/passages-zh.jsonl` (a top-level suite file; the suite `content_hash` moved off the
> pre-zh `8267ae90…`), `alignment.jsonl` sits beside this file in `eval/packs/zh-b3/` (an EN↔zh provenance
> table, never a suite item file — the loader globs every top-level `*.jsonl`), and this README is the
> RECORD of the staged state as it stood. Everything below it describes that pre-promotion state; the line
> cites (`goldset.py:8-13`, `:186`, `:489-508`) are as of 2026-09-17.

_(original heading: "the zh extraction pack (STAGED, not yet in the suite)")_

84 zh passages = 7 claim-eligible source types × 12, a Fable translation of a stratified slice of
`eval/gold/extraction/passages.jsonl` — **agent-side, no model plane**. Produced by
`scripts/w8-3-laneC/track3_regenerate.py` from `scripts/w8-3-laneC/track3_alignment_source.py` and
reproducible byte for byte (`--check`); **never hand-edited** (the S58 rule). Freeze record:
`eval/reports/session-93/w8-3/lane-C/track3-freeze.json`.

Trust label: **`synthetic-aligned, Fable-revalidated`**, which is defensible here and only here —
the EN side is gold known by construction, so `value_norm`, `value_type`, `attribute_hint`,
`modality`, `polarity`, `scope`, `source_confidence` and the entity classifications are **copied
from the EN row and never re-derived**. Only surfaces and spans are new.

## Why it is in a subdirectory

`load_suite` reads **every top-level `*.jsonl`** in the suite directory (`goldset.py:8-13`) and
`ExtractionPassage.language` is `Literal["en","ru","mixed"]` (`goldset.py:186`), so a
`passages-zh.jsonl` placed in `eval/gold/extraction/` is LOADED and every row fails — measured: 84
violations plus a `content_hash` mismatch, reddening `test_volume_floors_met_on_real_gold` and five
siblings. `compute_content_hash` covers the same file set (`:489-508`), so a subdirectory is
invisible to both and the suite's hash stays at its **pre-zh** value
`8267ae902f6a736b4980e69be863a3e3f807cc3e649dfa141da09ac608da6808` — which is also the hash B3's
frozen RU/EN pack must be cited by.

**Promotion into the suite is one `git mv` AFTER lane Z's B3 W3.4 enum opening merges**, with
`eval/gold/extraction/manifest.json` regenerated in the same commit
(`km-eval hash --suite extraction --write`). W8-4 step 5 owns that.

## ⚠ The selection rule, and what the pack therefore CANNOT measure

Nothing pre-registered a selection rule, so it is recorded here rather than left to be inferred:

- **one-claim rows only.** The EN gold is 347 rows with `{1 claim: 302, 0 claims: 45}`; the 84
  selected rows are **all one-claim**, chosen claim-bearing-first then shortest.
- **no zero-claim (negative) passages.** The EN gold is **13 % negatives**; this pack is **0 %**.
- **EN-sourced only.** No RU-sourced row was translated, so no RU→zh alignment exists here.
- value types: quantity 54 · enum 18 · identifier 6 · boolean 3 · date 3.

**Consequence, stated plainly: this pack cannot read precision on abstention.** A pack with no
negatives cannot tell an extractor that correctly emits nothing from one that emits something on
every passage — and B3's demonstration leg (a) runs on it. Any reading off this pack is a **recall-
and-span** reading, not a precision-on-abstention one, and must say so.

**If 7 × 12 was meant to include negatives**, the fix is a pre-registered negative slice (e.g. 2 of
12 per cell) added through the same regeneration script **before** the pack is called frozen for
W8-4. After the freeze it is a second pack, not an edit to this one.

## Loading is lane-Z-gated

`km-eval validate --suite extraction` will REFUSE a zh row until the enum opening merges. That is
recorded, never asserted as passing.
