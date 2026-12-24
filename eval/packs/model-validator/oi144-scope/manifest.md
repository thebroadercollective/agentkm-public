# OI-144 scope-fidelity probe pack — INPUT manifest

**Pack:** `eval/packs/model-validator/oi144-scope/pack.jsonl` (90 items, one JSON object per line)
**Built:** 2026-08-30, offline, zero production writes.
**Governing design:** `docs/plans/evolution-2/model-probe-and-validator-design.md` §1.1–§1.5 (Rev 2).
**Defect under test:** OI-144 mechanism 1 — omitted / asymmetrically-emitted scope key
(`docs/plans/open-items.md` § OI-144; family shapes from
`docs/progress/session-16/hard-tension-triage.md` §3.4).

> ⚠ **This is the INPUT pack only.** It carries NO `expected_scopes` and no labels of any kind.
> Labels are authored later by two independent blind Fable passes (design §1.2), and the
> D-IMPL-226 dispute rule applies: items where the two passes disagree are excluded from the
> denominator or marked uncertain, and a scoring dispute at run time resolves by EXCLUSION.
> Labels bind to TEXT (quote-anchored), never to chunk UUIDs — corpus-A chunk boundaries differ
> from the pre-reset ones, and the non-corpus-A text has no chunk id at all. Every `text` value
> is byte-verbatim from its source; do not re-wrap, re-normalize or trim it.

## Item schema

| field | meaning |
|---|---|
| `item_id` | `sc-001` … `sc-090`, stable |
| `family` | one of `lng-ru`, `rfc791`, `layerskip`, `covid`, `rfc2104`, `sha2-vectors`, `fresh`, `control`, `w2-anchor` |
| `provenance` | `corpus-a-chunk` \| `raw-source-chunked` \| `authored` \| `w2-gold` |
| `language` | `ru` \| `en` |
| `source_doc` | corpus-A: `<filename>#seq=<n>` · raw: `<relpath>#chunker_seq=<n>` · authored: `authored/…#part=<n>` · W2: the **gold id** (`ext-NNNN`), so the anchor scorer can join to `eval/gold/extraction/passages.jsonl` |
| `text` | the chunk text, verbatim |
| `notes` | one-line selection rationale + the measured char/token count |

## Provenance table (design §1.2, with per-family counts)

| family | n | provenance | language | source |
|---|---:|---|---|---|
| `lng-ru` (RU LNG terminal/plant capacity — the 16-tension family) | 14 | `corpus-a-chunk` | ru 14 | `energy_ru_lng-market-q3-2025-seala.html` |
| `rfc791` (example datagrams / fragments) | 5 | `corpus-a-chunk` | en 5 | `rfc791.mhtml` |
| `layerskip` (benchmark table) | 5 | `corpus-a-chunk` | en 5 | `aiinference_layerskip-self-speculative.txt` (`kind='table'` chunks) |
| `covid` (dosing / dose counts / age bands) | 12 | `corpus-a-chunk` | en 12 | `2025–2026 COVID-19 Vaccination Guidance _ Covid _ CDC.mhtml` (5), `interim-clinical-considerations.pdf` (5), `Green_Book_chapter_Covid_14a_17_3_26.pdf` (2) |
| `rfc2104` (HMAC) | 2 | `raw-source-chunked` | en 2 | `~/source/corpus-prep/been-converted/crypto_en_rfc2104-hmac.txt` through the repo chunker |
| `sha2-vectors` (SHA-2 / RFC 4634 substitute) | 10 | `corpus-a-chunk` 6 + `authored` 4 | ru 6 / en 4 | `crypto_ru_sha2-wikipedia.pdf` + an authored RFC-4634-style test-vector page |
| `fresh` (other corpus-A table/parameter families) | 12 | `corpus-a-chunk` | ru 7 / en 5 | AES FIPS-197, FIPS 186-5, RFC 8446, RU AES/oil/coal/LNG/Nord-Stream wikipedia |
| **scope-bearing subtotal** | **60** | | **ru 27 / en 33** | |
| `control` (no scope-requiring facts — over-emission watch) | 20 | `corpus-a-chunk` | ru 8 / en 12 | 14 corpus-A documents outside the named families |
| `w2-anchor` | 10 | `w2-gold` | ru 5 / en 5 | `eval/gold/extraction/passages.jsonl` |
| **total** | **90** | | **ru 40 / en 50** | |

Scope keys represented in the W2 anchors: `impeller` (265 mm / 240 mm / standard / reduced),
`firmware` (2.1 EN, 3.0 RU), `mode` (`duty: peak`), `seal` (FKM / EPDM). Every anchor item is a
gold passage whose own `claims[].scope` is non-empty, so the anchor delta measures the same
property the probe measures.

## Selection method

**Selection criterion (all 60 scope-bearing items).** A chunk qualifies only when the chunk text
itself contains BOTH the competing parameter values AND the discriminator that separates them
(table row/column label, algorithm/variant name, product name, age band, example/figure identity,
country/facility name). This is the "grounded in the chunk" requirement of design §1.3-P-A: a
chunk whose discriminator lives in a neighbouring chunk cannot be scored for emission without
asking the model to fabricate.

- **Corpus-A (74 items = 54 named-family/`fresh` + 20 `control`).**
  Pulled READ-ONLY from the live `km` database over `documents.filename` + `chunks.seq`
  (both indexed: `chunks_doc_id_seq_key`), inside a transaction with
  `SET LOCAL statement_timeout = '10s'`, ending in `ROLLBACK`. No `GROUP BY` / `ORDER BY` /
  `DISTINCT` over any `vector(1024)` column, no `ANALYZE`, no writes (OI-201 class discipline).
  Candidate pools were dumped with `row_to_json` under the same discipline (`LIMIT`-bounded), then
  read and selected by hand. `chunks.kind` was **not** restricted to `'text'`: the LayerSkip
  benchmark tables, the CDC schedule tables and most of the `fresh` items are `kind='table'`
  chunks, which a text-only filter silently drops.
- **RFC 2104 (2 items).** The raw source is a **scanned** PDF (`scan-converted/…pdf`, 8 MB, image
  pages) with no text layer, so it was NOT the extraction input — see deviation D1. The pre-scan
  text (`been-converted/crypto_en_rfc2104-hmac.txt`, 22,297 chars) was passed through
  `km.ingest.typography.normalize_typography` (identity on this file — verified) and then through
  `km.ingest.chunk.chunk_document` offline with the **effective** config
  (`effective_config(conn, load_config().toml)`, a read-only overlay of `km.config` over
  `km.toml` — `target_tokens_max=900`, `overlap_fraction=0.15`, `hard_cap_tokens=8000`,
  tokenizer `models/bge-m3-tokenizer.json`), `source_type='standard'`, `doc_language='en'`,
  no figures / quoted spans / front-matter. Deterministic, no LLM, no DB writes. It produced 7
  drafts; items `sc-075` (`chunker_seq=1`) and `sc-076` (`chunker_seq=5`) were selected.
- **Authored SHA/HMAC page (4 items).** No RFC 4634 / FIPS 180-4 source exists in corpus A or in
  the 636-file promoted manifest, exactly as design §1.2 anticipated. The four authored parts form
  one coherent RFC-style test-vector appendix: a six-variant parameter table (digest/block/word/
  max-input/rounds), a single-message multi-algorithm digest block, a two-test-case block where
  message length and algorithm both vary, and an HMAC block (2 test cases × 4 HMAC variants with
  `key_len`/`data_len`). **All digests and HMAC values were computed with Python `hashlib`/`hmac`,
  not recalled** — they are correct, so a grounding check against the chunk cannot be poisoned by
  an authoring error.
- **Controls (20 items).** Drawn from a corpus-wide read-only pool of `kind='text'` chunks of
  350–1,400 chars matching `text !~ '[0-9]'` (a digit-free filter is a cheap, strong proxy for
  "no parameter family"), then hand-screened to keep definitional/narrative prose and to reject
  navigation furniture, link lists, cookie banners and bibliographies. 14 distinct documents, none
  of them a named-family document except the two LayerSkip prose sections (deliberate: they sit in
  the same document as the benchmark tables, so a model that over-emits `configuration` scope keys
  by document-level contagion is caught).
- **W2 anchors (10 items).** From the 60 gold passages whose `claims[].scope` is non-empty,
  sampled 5 EN / 5 RU across all four scope keys present in that set. `source_doc` carries the
  bare gold id.

## Deviations from the design

- **D1 — RFC 2104 source file.** Design §1.2 names `~/source/corpus-prep/scan-converted/`
  (`crypto_en_rfc2104-hmac.pdf`). That file is a rasterised scan with no text layer; extracting it
  would require the OCR model and would put an OCR error term inside a probe that is measuring
  scope emission. The pre-scan text of the same document
  (`been-converted/crypto_en_rfc2104-hmac.txt`) was used instead. Consequence: this family's text
  is cleaner than what the scanned file would have produced through the pipeline. Neither file is
  ingested in `km`, so the design's "NOT ingested" property holds either way.
- **D2 — RFC 2104 is n=2, not n=1.** Design §1.5 pre-registers RFC 2104 at n=1 and labels it
  DIRECTIONAL ONLY. Two chunks are included (`sc-075`, the `B=64` / `L=16 for MD5` / `L=20 for
  SHA-1` definition; `sc-076`, the three test vectors with `data_len` 8/28/50 — tension
  `7f236c12`). The cell is still far below n≈10 and **stays DIRECTIONAL ONLY**; the count change
  does not promote it.
- **D3 — chunk length band.** Design guidance prefers 300–2,000 chars. 10 of the 60 scope-bearing
  items fall outside it, each for a stated reason:
  - `sc-016` (2,207) / `sc-017` (2,060) — RFC 791 Appendix A: the whole family is 1.5–2.2 kB
    chunks; splitting them would break the datagram diagrams the discriminator lives in.
  - `sc-027` (250) — CDC Table 1c footnote: two products, two dosages, one sentence. Short, and
    the densest scope case in the document.
  - `sc-037` (2,266) / `sc-040` (2,107) / `sc-041` (2,605) — `crypto_ru_sha2-wikipedia.pdf` chunks
    as the chunker actually cut them; `sc-041` is the RU worked-example digest block, the closest
    real analogue to the missing RFC 4634 test-vector page.
  - `sc-043` (177) — FIPS-197 Figure 4 `Key Length (Nk) / Block Size (Nb) / Number of Rounds (Nr)`
    table. It is 177 chars and it is the literal source shape of tensions `273cdea2` / `651aac46`;
    excluding it on length would have removed the cleanest AES case in the corpus.
  - `sc-075` (3,761) / `sc-076` (3,355) — deterministic chunker output for RFC 2104; not
    hand-trimmable without breaking the "through the repo chunker" property.
  - W2 anchors (`sc-081`…`sc-090`, 66–133 chars) are gold passages, deliberately short; the band
    is a corpus-chunk guideline and does not apply to them.
- **D4 — `fresh` is 12, not "~10".** Twelve were kept to hold the RU/EN balance (7 ru / 5 en) and
  to cover four distinct discriminator shapes (variant, field/deposit, country, year). Total
  scope-bearing count is exactly 60 either way.
- **D5 — `lng-ru` is 14, not 16.** The pre-reset family was 16 tensions; corpus-A chunk boundaries
  differ, and 14 country sections carry a self-contained facility/terminal capacity plus its
  discriminator. Two further sections (Qatar `seq=23`, Japan `seq=40`) were rejected as >2 kB
  narrative where the capacity fact is buried in geopolitics.
- **D6 — `covid` documents.** The design names three COVID documents; all three are ingested and
  all three are represented. However, the CDC/interim **schedule tables themselves** were rejected
  for the scope-bearing set: the chunker splits the age-band header (`### 1d: Ages 12–64 years`)
  away from the table body, so the age discriminator is not in the table chunk. The **footnote**
  chunks were taken instead — they carry the product discriminator and the per-product dosage in
  the same chunk (the `de9c7089` / `7c8b9164` shape), and two of them (`sc-031`, `sc-033`) also
  carry an age-band header (`1d: Ages 12–64 years`, `2b: Ages 5–11 years`). The two Green Book table chunks (`seq=2` age-band outcome rates,
  `seq=66` campaign × eligibility × vaccines) are self-contained and were taken as tables.

## Surprises worth recording

1. **`kind='table'` chunks are invisible to a `kind='text'` filter and hold most of the defect
   surface.** The LayerSkip benchmark tables (the `792d74b3` / `a5e201f6` / `3dafb2c8` family) are
   `kind='table'` chunks `seq=6/8/10/12/14`; a text-only dump of that document returns 25 of its
   37 chunks and none of the tables. Same for the CDC schedule tables and the FIPS-197 Figure 4
   table. Any future OI-144 measurement that filters on `kind='text'` will silently miss the
   family it is measuring.
2. **`crypto_en_sha-fips180-4.pdf` is genuinely absent from corpus A** (16 of the 63 class-B
   tensions came from it). Confirmed by filename probe over `km.documents`. The design's
   substitution (RU SHA-2 wikipedia + an authored page) is therefore not a convenience — it is the
   only option, and the `sha2-vectors` family is 6/10 RU as a result.
3. **CDC/interim chunk boundaries split table headers from table bodies** (see D6). This is itself
   a plausible contributor to the original omitted-scope tensions: at extraction time the model
   never saw the age band and the table rows in the same request.
4. **The `interim-clinical-considerations.pdf` text carries `ﬁ` ligatures** (`Pﬁzer-BioNTech`,
   `ﬁrst`) that survive into the chunk text — the same ligature variant that appears in tensions
   `9b6c8405` / `85053664`. Preserved verbatim; label authors must quote-anchor on the ligature
   form, not the ASCII form.
5. **RFC 2104's text chunk `sc-076` contains a form-feed (`\x0c`) page break.** Verbatim from the
   source; JSON-escaped in the pack as ``.
6. `normalize_typography` was an **identity** on the RFC 2104 source (verified) — the file was
   already clean, so no offset drift is possible between the pack text and the chunker's spans.

## Reproduction

The DB reads are plain indexed lookups on `(documents.filename, chunks.seq)` and the RFC 2104
chunking is deterministic, so the pack rebuilds byte-identically as long as the `km` corpus-A
ingest and `[chunk]` effective config are unchanged. Scratchpad build artefacts (candidate dumps,
the chunker driver, the selection spec) were kept out of the repo deliberately: the pack itself is
the frozen artefact (design §2.7).

## Labels (2026-08-30, dual-blind Fable passes + deterministic merge)

- `labels-a.jsonl` / `labels-b.jsonl`: independent blind passes (A: 209 labels / 10 uncertain;
  B: 203 / 28). Neither read the other; anchors machine-verified byte-exact in both.
- `labels-final.jsonl`: the merged yardstick — **147 labels = 136 exact-agreement + 11
  key-ambiguous** (both passes agree the fact needs scope and agree the VALUE; they split on
  the frozen-vocab key → the label carries `accepted_keys` with both — pinned at merge time,
  before any model run). **44 one-sided labels EXCLUDED** (`labels-excluded.jsonl`) per the
  D-IMPL-226 dispute rule; 3 scope items (sc-025/sc-037/sc-048) end with zero labels — both
  or either pass found no scope emittable without fabrication (they behave as extra controls).
  Strict inter-pass union agreement 147/265 = 55% — the dual-blind protocol is the reason the
  final set is trustworthy. Negatives and uncertains are carried as ADVISORY context only.
- Scorer notes bound by the passes' findings: anchors avoid NBSP runs but item texts contain
  U+00A0 (a whitespace-normalizing scorer silently breaks); sc-035/sc-038 carry
  conversion-garbled surfaces (grounding checks must expect the mangled forms); two items
  carry two-dimensional scope (sc-046/sc-080) — one axis labeled, the other advisory.
- Merge tool: deterministic script (scratchpad `merge_labels.py`, rules quoted above);
  trust label: **Fable-silver pack, synthetic-anchored** (design §1.3).
